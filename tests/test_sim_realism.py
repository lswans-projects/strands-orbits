"""Sim realism tests for light-time, processing, drops, and contact windows."""

import unittest
from datetime import timedelta

from strands_orbits import (
    TLE,
    Command,
    CommandGate,
    CommunicationModel,
    ContactWindow,
    ManifestRegistry,
    Simulation,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


class SimRealismTest(unittest.TestCase):
    def make_sim(self, communication: CommunicationModel) -> Simulation:
        sim = Simulation(start_time=FAKE_EPOCH, communication=communication)
        sim.add_satellite(
            "FAKE-1",
            TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2),
        )
        return sim

    def make_gate(self, sim: Simulation) -> CommandGate:
        return CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)

    def command(self, command_id: str = "cmd", *, expires_in: float = 600) -> Command:
        return Command(
            command_id=command_id,
            satellite_id="FAKE-1",
            kind="maneuver",
            parameters={"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
            issued_at=FAKE_EPOCH,
            expires_at=FAKE_EPOCH + timedelta(seconds=expires_in),
        )

    def test_light_time_and_processing_delay_queue_delivery(self) -> None:
        sim = self.make_sim(CommunicationModel(light_time_delay_seconds=2.5, processing_delay_seconds=1.0))
        gate = self.make_gate(sim)
        command = self.command()
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "queued")
        self.assertEqual(gate.service.pending_count, 1)
        self.assertEqual(
            gate.service.pending_deliver_at(command.command_id),
            FAKE_EPOCH + timedelta(seconds=3.5),
        )
        sim.step(3.5)
        self.assertEqual(gate.service.execution_count, 1)
        self.assertEqual(gate.service.pending_count, 0)

    def test_drop_probability_one_drops_command(self) -> None:
        sim = self.make_sim(CommunicationModel(drop_probability=1.0, seed=7))
        gate = self.make_gate(sim)
        command = self.command()
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "dropped")
        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "dropped")

    def test_contact_window_blocks_then_allows(self) -> None:
        window = ContactWindow(
            satellite_id="FAKE-1",
            start=FAKE_EPOCH + timedelta(seconds=10),
            end=FAKE_EPOCH + timedelta(seconds=20),
            ground_station="FAKE-GS",
            verified=True,
        )
        sim = self.make_sim(CommunicationModel(contact_windows=(window,)))
        gate = self.make_gate(sim)
        command = self.command()
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        blocked = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(blocked.status, "no_contact")
        self.assertEqual(gate.service.execution_count, 0)

        sim.step(10)
        allowed = gate.submit(command, approval=approval, now=sim.time)
        self.assertEqual(allowed.status, "executed")
        self.assertEqual(gate.service.execution_count, 1)

    def test_queued_command_expires_before_delivery(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=10)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "queued")
        sim.step(20)
        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.pending_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "stale")

    def test_queued_command_does_not_survive_link_loss(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")

        sim.set_link_available(False)
        sim.set_link_available(True)
        sim.step(100)

        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.pending_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "denied")
        self.assertIn("fresh approval", gate.service.delivery_log[-1].reason)

    def test_expire_pending_clears_delivery_queue(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")

        gate.expire_pending(now=FAKE_EPOCH)
        self.assertEqual(gate.service.pending_count, 0)
        sim.step(100)

        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "stale")

    def test_queued_command_mutation_after_approval_is_denied(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")

        command.parameters["delta_v_m_s"] = 50.0  # type: ignore[index]
        sim.step(100)

        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "denied")
        self.assertIn("changed", gate.service.delivery_log[-1].reason)

    def test_queued_command_can_retry_after_link_loss(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")

        sim.set_link_available(False)
        sim.set_link_available(True)
        sim.step(100)
        self.assertEqual(gate.service.delivery_log[-1].status, "denied")

        retry = gate.submit(command, approval=approval, now=sim.time)
        self.assertEqual(retry.status, "denied")
        fresh = gate.approvals.approve(command, "alice", now=sim.time)
        self.assertEqual(gate.submit(command, approval=fresh, now=sim.time).status, "queued")
        sim.step(100)
        self.assertEqual(gate.service.execution_count, 1)

    def test_terminal_queued_command_releases_conflict(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        first = self.command(command_id="stale-queued", expires_in=10)
        first_approval = gate.approvals.approve(first, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(first, approval=first_approval, now=FAKE_EPOCH).status, "queued")
        sim.step(100)
        self.assertEqual(gate.service.delivery_log[-1].status, "stale")

        second = self.command(command_id="next-maneuver", expires_in=600)
        second_approval = gate.approvals.approve(second, "alice", now=sim.time)
        result = gate.submit(second, approval=second_approval, now=sim.time)

        self.assertEqual(result.status, "queued")

    def test_resolve_conflict_releases_terminal_queued_maneuver(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        first = self.command(command_id="stale-queued", expires_in=10)
        first_approval = gate.approvals.approve(first, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(first, approval=first_approval, now=FAKE_EPOCH).status, "queued")
        second = self.command(command_id="held-maneuver", expires_in=600)
        second_approval = gate.approvals.approve(second, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(second, approval=second_approval, now=FAKE_EPOCH).status, "held")
        sim.step(100)
        self.assertEqual(gate.service.delivery_log[-1].status, "stale")

        result = gate.resolve_conflict(second.command_id, now=sim.time)

        self.assertEqual(result.status, "queued")

    def test_link_loss_expires_queue_before_retry(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")

        sim.set_link_available(False)
        sim.set_link_available(True)

        retry = gate.submit(command, approval=approval, now=sim.time)
        self.assertEqual(retry.status, "denied")
        self.assertEqual(gate.service.pending_count, 0)
        fresh = gate.approvals.approve(command, "alice", now=sim.time)
        self.assertEqual(gate.submit(command, approval=fresh, now=sim.time).status, "queued")

    def test_resolve_conflict_defaults_to_simulation_time(self) -> None:
        sim = self.make_sim(CommunicationModel())
        gate = self.make_gate(sim)
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        first_approval = gate.approvals.approve(first, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(first, approval=first_approval, now=FAKE_EPOCH).status, "executed")
        second_approval = gate.approvals.approve(second, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(second, approval=second_approval, now=FAKE_EPOCH).status, "held")
        gate.complete(first.command_id)

        result = gate.resolve_conflict(second.command_id)

        self.assertEqual(result.status, "executed")

    def test_missing_satellite_at_delivery_is_denied(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")
        del sim._satellites["FAKE-1"]

        sim.step(100)

        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "denied")

    def test_queued_delivery_communication_errors_are_denied(self) -> None:
        sim = self.make_sim(CommunicationModel(processing_delay_seconds=100))
        gate = self.make_gate(sim)
        command = self.command(expires_in=600)
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")
        sim.communication = object()  # type: ignore[assignment]

        sim.step(100)

        self.assertEqual(gate.service.execution_count, 0)
        self.assertEqual(gate.service.delivery_log[-1].status, "denied")

    def test_service_communication_errors_are_denied(self) -> None:
        sim = self.make_sim(CommunicationModel())
        gate = self.make_gate(sim)
        command = self.command()
        receipt = gate.service.issue_receipt(command, gate_token=gate._gate_token)
        sim.communication = object()  # type: ignore[assignment]

        result = gate.service.execute(receipt, command, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertEqual(gate.service.execution_count, 0)

    def test_unverified_contact_window_is_not_used(self) -> None:
        window = ContactWindow(
            satellite_id="FAKE-1",
            start=FAKE_EPOCH - timedelta(seconds=1),
            end=FAKE_EPOCH + timedelta(seconds=20),
            ground_station="FAKE-GS",
            verified=False,
        )
        sim = self.make_sim(CommunicationModel(contact_windows=(window,)))
        gate = self.make_gate(sim)
        command = self.command()
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "no_contact")
        self.assertEqual(gate.service.execution_count, 0)

    def test_verified_window_wins_over_overlapping_unverified_window(self) -> None:
        unverified = ContactWindow(
            satellite_id="FAKE-1",
            start=FAKE_EPOCH - timedelta(seconds=1),
            end=FAKE_EPOCH + timedelta(seconds=20),
            ground_station="FAKE-GS",
            verified=False,
        )
        verified = ContactWindow(
            satellite_id="FAKE-1",
            start=FAKE_EPOCH - timedelta(seconds=1),
            end=FAKE_EPOCH + timedelta(seconds=20),
            ground_station="FAKE-GS",
            verified=True,
        )
        model = CommunicationModel(contact_windows=(unverified, verified))
        self.assertEqual(model.in_contact("FAKE-1", FAKE_EPOCH), (True, True))

    def test_geometry_light_time_is_positive(self) -> None:
        from strands_orbits import GroundStation

        sim = self.make_sim(
            CommunicationModel(
                use_geometry=True,
                ground_station=GroundStation("FAKE-GS", latitude_deg=0.0, longitude_deg=0.0),
            )
        )
        gate = self.make_gate(sim)
        command = self.command()
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "queued")
        record = gate.service.delivery_log[-1]
        self.assertGreater(record.light_time_seconds, 0)
        self.assertGreater(record.deliver_at, FAKE_EPOCH)

    def test_clear_estop_without_active_stop_keeps_link_loss(self) -> None:
        sim = self.make_sim(CommunicationModel())
        sim.set_link_available(False)

        sim.clear_estop("alice")

        self.assertFalse(sim.link_available)
        self.assertTrue(sim.safe_mode)

    def test_clear_estop_restores_link_state_from_before_estop(self) -> None:
        sim = self.make_sim(CommunicationModel())
        sim.set_link_available(False)
        sim.estop("fault", actor="agent")

        sim.clear_estop("alice")

        self.assertFalse(sim.link_available)
        self.assertTrue(sim.safe_mode)

    def test_link_loss_during_estop_survives_clearance(self) -> None:
        sim = self.make_sim(CommunicationModel())
        sim.estop("fault", actor="agent")

        sim.set_link_available(False)
        sim.clear_estop("alice")

        self.assertFalse(sim.link_available)
        self.assertTrue(sim.safe_mode)

    def test_link_restore_during_estop_clears_saved_safe_mode(self) -> None:
        sim = self.make_sim(CommunicationModel())
        sim.set_link_available(False)
        sim.estop("fault", actor="agent")

        sim.set_link_available(True)
        sim.clear_estop("alice")

        self.assertTrue(sim.link_available)
        self.assertFalse(sim.safe_mode)

    def test_link_availability_requires_boolean(self) -> None:
        sim = self.make_sim(CommunicationModel())
        with self.assertRaises(ValueError):
            sim.set_link_available("false")  # type: ignore[arg-type]
        self.assertTrue(sim.link_available)


if __name__ == "__main__":
    unittest.main()
