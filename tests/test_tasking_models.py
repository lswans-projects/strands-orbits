import ast
import socket
import threading
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import ClassVar
from unittest import mock

from strands_orbits import (
    ChargeSat,
    CommandSpec,
    ManifestError,
    SatelliteManifest,
    SatelliteStatus,
    SatelliteStatusStore,
    StaleStatusError,
    StatusWriteError,
    Task,
)

TASKING_DIR = Path(__file__).resolve().parents[1] / "src" / "strands_orbits" / "tasking"
FIXED_TIME = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)


class _BurnTask(Task):
    kind = "burn"
    is_maneuver = True
    expected_duration = timedelta(seconds=30)
    required_parameters = frozenset({"delta_v_m_s"})
    allowed_parameters = frozenset({"delta_v_m_s", "targets"})
    parameter_types: ClassVar = {"delta_v_m_s": (int, float), "targets": (list, tuple)}
    parameter_limits: ClassVar = {"delta_v_m_s": (0.0, 50.0)}


class TaskModelTest(unittest.TestCase):
    def test_task_digest_is_stable_and_ignores_runtime_identity(self) -> None:
        first = ChargeSat(command_id="cmd-a", parameters={"target_mode": "sun"})
        second = ChargeSat(command_id="cmd-b", parameters={"target_mode": "sun"})
        self.assertEqual(first.digest(), second.digest())
        self.assertRegex(first.digest(), r"^[0-9a-f]{64}$")
        self.assertNotEqual(first.digest(), ChargeSat(parameters={"target_mode": "charge"}).digest())
        with self.assertRaises(TypeError):
            first.parameters["target_mode"] = "charge"  # type: ignore[index]

    def test_task_validates_parameters_at_build(self) -> None:
        with self.assertRaises(ValueError):
            ChargeSat(parameters={})
        with self.assertRaises(ValueError):
            ChargeSat(parameters={"target_mode": "sun", "extra": 1})
        with self.assertRaises(TypeError):
            ChargeSat(parameters={"target_mode": 3})
        task = ChargeSat(command_id="", parameters={"target_mode": "sun"})
        self.assertRegex(task.command_id, r"^[0-9a-f]{32}$")
        self.assertNotEqual(task.command_id, ChargeSat(parameters={"target_mode": "sun"}).command_id)

    def test_task_rejects_bad_numbers_names_and_blank_kind(self) -> None:
        with self.assertRaises(TypeError):
            _BurnTask(parameters={"delta_v_m_s": True})
        with self.assertRaises(ValueError):
            _BurnTask(parameters={"delta_v_m_s": float("nan")})
        with self.assertRaises(ValueError):
            _BurnTask(parameters={"delta_v_m_s": 51.0})
        with self.assertRaises(ValueError):
            _BurnTask(parameters={"delta_v_m_s": 1.0, "targets": [float("inf")]})
        with self.assertRaises(ValueError):
            _BurnTask(parameters={"delta_v_m_s": 10**400})
        with self.assertRaises(ValueError):
            _BurnTask(parameters={"delta_v_m_s": 1, "targets": [10**5000]})
        with self.assertRaises(ValueError):
            ChargeSat(command_id="  ", parameters={"target_mode": "sun"})
        with self.assertRaises(ValueError):
            ChargeSat(parameters={"target_mode": "sun", "bad\nname": "x"})
        with self.assertRaises(ValueError):
            Task()

    def test_task_freezes_nested_parameters(self) -> None:
        source = [1.0, {"a": [2.0]}]
        task = _BurnTask(parameters={"delta_v_m_s": 1, "targets": source})
        source.append(3.0)
        targets = task.parameters["targets"]
        self.assertIsInstance(targets, tuple)
        self.assertEqual(len(targets), 2)
        with self.assertRaises(TypeError):
            targets[1]["a"] = ()
        self.assertIsInstance(targets[1]["a"], tuple)

    def test_unknown_manifest_kind_denied(self) -> None:
        task = ChargeSat(parameters={"target_mode": "sun"})
        with self.assertRaises(ManifestError):
            task.require_manifest(SatelliteManifest("FAKE-1", {}))
        task.require_manifest(SatelliteManifest("FAKE-1", {"charge_sat": CommandSpec("charge_sat")}))

    def test_base_task_apply_not_implemented(self) -> None:
        class _Plain(Task):
            kind = "plain"

        with self.assertRaises(NotImplementedError):
            _Plain().apply(SatelliteStatus("FAKE-1"))

    def test_expiry_is_aware_and_in_digest(self) -> None:
        params = {"target_mode": "sun"}
        early = ChargeSat(parameters=params, expires_at=FIXED_TIME)
        late = ChargeSat(parameters=params, expires_at=FIXED_TIME + timedelta(hours=1))
        self.assertNotEqual(early.digest(), late.digest())
        with self.assertRaises(ValueError):
            ChargeSat(parameters=params, expires_at=datetime(2026, 1, 1))
        offset = timezone(timedelta(hours=5))
        task = ChargeSat(parameters=params, expires_at=datetime(2024, 1, 1, 17, 0, tzinfo=offset))
        self.assertEqual(task.expires_at, FIXED_TIME)
        self.assertIs(task.expires_at.tzinfo, UTC)


class SatelliteStatusTest(unittest.TestCase):
    def test_unknown_status_reads_unknown(self) -> None:
        status = SatelliteStatusStore().register("FAKE-1")
        self.assertIs(status.known, False)
        self.assertEqual(status.version, 0)
        data = status.as_dict()
        self.assertEqual(data["status"], "unknown")
        for name in ("mode", "battery_percent", "storage_gb", "image_count", "last_confirmed_command_id"):
            self.assertIsNone(data[name])
            self.assertIsNone(getattr(status, name))

    def test_confirmed_status_as_dict_uses_iso_times(self) -> None:
        status = SatelliteStatus(
            "FAKE-1",
            version=1,
            mode="sun",
            last_confirmed_command_id="cmd-1",
            status_updated_at=FIXED_TIME,
        )
        data = status.as_dict()
        self.assertEqual(data["status"], "confirmed")
        self.assertEqual(data["mode"], "sun")
        self.assertEqual(data["status_updated_at"], FIXED_TIME.isoformat())

    def test_duplicate_satellite_registration_fails(self) -> None:
        store = SatelliteStatusStore()
        store.register("FAKE-1")
        with self.assertRaises(ValueError):
            store.register("FAKE-1")
        with self.assertRaises(ValueError):
            store.register("  ")
        with self.assertRaises(KeyError):
            store.get("FAKE-2")

    def test_only_apply_confirmed_writes_status_and_bumps_version(self) -> None:
        store = SatelliteStatusStore(clock=lambda: FIXED_TIME)
        original = store.register("FAKE-1")
        updated = store.apply_confirmed(
            "FAKE-1",
            command_id="cmd-1",
            expected_version=0,
            apply=lambda status: replace(status, mode="sun"),
        )
        self.assertEqual(updated.version, original.version + 1)
        self.assertEqual(updated.mode, "sun")
        self.assertEqual(updated.last_confirmed_command_id, "cmd-1")
        self.assertEqual(updated.status_updated_at, FIXED_TIME)
        self.assertIs(updated.known, True)
        self.assertEqual(store.get("FAKE-1"), updated)
        with self.assertRaises(StaleStatusError):
            store.apply_confirmed("FAKE-1", command_id="cmd-2", expected_version=0, apply=lambda s: s)
        with self.assertRaises(StatusWriteError):
            store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=1, apply=lambda s: s)
        self.assertEqual(store.get("FAKE-1"), updated)

    def test_apply_confirmed_rejects_bad_candidates(self) -> None:
        store = SatelliteStatusStore(clock=lambda: FIXED_TIME)
        original = store.register("FAKE-1")
        for bad in (
            lambda s: replace(s, satellite_id="FAKE-2"),
            lambda s: replace(s, version=s.version + 5),
            lambda s: "not a status",
            lambda s: (store.get("FAKE-1"), s)[1],
        ):
            with self.assertRaises(StatusWriteError):
                store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=bad)
        self.assertEqual(store.get("FAKE-1"), original)
        store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: s)

    def test_apply_confirmed_rejects_non_datetime_clock(self) -> None:
        store = SatelliteStatusStore(clock=lambda: "now")  # type: ignore[arg-type,return-value]
        original = store.register("FAKE-1")
        with self.assertRaises(StatusWriteError):
            store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: s)
        self.assertEqual(store.get("FAKE-1"), original)

    def test_concurrent_writes_on_one_version_have_one_winner(self) -> None:
        store = SatelliteStatusStore(clock=lambda: FIXED_TIME)
        store.register("FAKE-1")
        errors: list[Exception] = []

        def write(index: int) -> None:
            try:
                store.apply_confirmed("FAKE-1", command_id=f"cmd-{index}", expected_version=0, apply=lambda s: s)
            except StaleStatusError as exc:
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(index,)) for index in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(errors), 19)
        self.assertEqual(store.get("FAKE-1").version, 1)

    def test_apply_raising_leaves_status_unchanged(self) -> None:
        store = SatelliteStatusStore(clock=lambda: FIXED_TIME)
        original = store.register("FAKE-1")

        def boom(status: SatelliteStatus) -> SatelliteStatus:
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=boom)
        self.assertEqual(store.get("FAKE-1"), original)
        updated = store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: s)
        self.assertEqual(updated.last_confirmed_command_id, "cmd-1")

    def test_apply_has_no_io_or_clock(self) -> None:
        status = SatelliteStatus("FAKE-1")
        task = ChargeSat(parameters={"target_mode": "sun"})
        with (
            mock.patch("builtins.open", side_effect=AssertionError("open called")),
            mock.patch.object(socket, "socket", side_effect=AssertionError("socket called")),
        ):
            result = task.apply(status)
        self.assertEqual(result.mode, "sun")
        self.assertEqual(result.satellite_id, "FAKE-1")
        self.assertEqual(result.version, status.version)
        self.assertIsNone(result.status_updated_at)

    def test_task_modules_import_no_boto3_or_aws_clients(self) -> None:
        banned = {"boto3", "botocore", "socket", "subprocess", "requests"}
        for name in ("task.py", "status.py"):
            tree = ast.parse((TASKING_DIR / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    roots = {node.module.split(".")[0]}
                else:
                    continue
                self.assertFalse(roots & banned, f"{name} imports {roots & banned}")


if __name__ == "__main__":
    unittest.main()
