import unittest
from dataclasses import replace
from datetime import UTC, datetime

import strands_orbits.simulation as simulation
from strands_orbits import SatelliteStatus, SatelliteStatusStore, StatusWriteError

FIXED_TIME = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
PHYSICAL_FIELDS = ("mode", "battery_percent", "storage_gb", "image_count")


def _store() -> SatelliteStatusStore:
    store = SatelliteStatusStore(clock=lambda: FIXED_TIME)
    store.register("FAKE-1")
    return store


class SatelliteStatusRequirementsTest(unittest.TestCase):
    def test_registered_status_has_stable_id_and_reads_unknown(self) -> None:
        status = SatelliteStatusStore().register("FAKE-1")
        self.assertEqual(status.satellite_id, "FAKE-1")
        self.assertEqual(status.version, 0)
        self.assertEqual(status.source, "unknown")
        data = status.as_dict()
        self.assertEqual(data["status"], "unknown")
        for name in PHYSICAL_FIELDS:
            self.assertIsNone(data[name])

    def test_duplicate_registration_fails(self) -> None:
        store = _store()
        with self.assertRaises(ValueError):
            store.register("FAKE-1")

    def test_confirmed_write_bumps_version_and_stores_command_id(self) -> None:
        store = _store()
        updated = store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: s)
        self.assertEqual(updated.version, 1)
        self.assertEqual(updated.last_confirmed_command_id, "cmd-1")

    def test_status_record_carries_storage_and_image_count(self) -> None:
        store = _store()
        store.apply_confirmed(
            "FAKE-1",
            command_id="cmd-1",
            expected_version=0,
            apply=lambda s: replace(s, storage_gb=1.25, image_count=3),
        )
        status = store.get("FAKE-1")
        self.assertEqual((status.storage_gb, status.image_count), (1.25, 3))
        data = status.as_dict()
        self.assertEqual((data["storage_gb"], data["image_count"]), (1.25, 3))

    def test_status_carries_source_and_age(self) -> None:
        store = _store()
        status = store.apply_confirmed(
            "FAKE-1",
            command_id="cmd-1",
            expected_version=0,
            apply=lambda s: replace(
                s,
                model="sgp4",
                tle_epoch=FIXED_TIME,
                tle_age_hours=6.0,
                error_range_km=(0.5, 2.0),
                source="telemetry",
            ),
        )
        data = status.as_dict()
        self.assertEqual(data["model"], "sgp4")
        self.assertEqual(data["tle_epoch"], FIXED_TIME.isoformat())
        self.assertEqual(data["tle_age_hours"], 6.0)
        self.assertEqual(data["error_range_km"], [0.5, 2.0])
        self.assertEqual(data["source"], "telemetry")

    def test_mark_uncertain_keeps_last_confirmed_status_and_version(self) -> None:
        store = _store()
        confirmed = store.apply_confirmed(
            "FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: replace(s, mode="sun")
        )
        marked = store.mark_uncertain("FAKE-1")
        self.assertEqual(marked, replace(confirmed, uncertain=True))
        self.assertEqual(marked.version, 1)
        self.assertEqual(store.get("FAKE-1"), marked)
        data = marked.as_dict()
        self.assertEqual(data["status"], "confirmed")
        self.assertIs(data["uncertain"], True)
        self.assertEqual(store.mark_uncertain("FAKE-1"), marked)

    def test_mark_uncertain_on_never_confirmed_status_still_reads_unknown(self) -> None:
        store = _store()
        status = store.mark_uncertain("FAKE-1")
        self.assertEqual(status.version, 0)
        data = status.as_dict()
        self.assertEqual(data["status"], "unknown")
        self.assertIs(data["uncertain"], True)
        for name in PHYSICAL_FIELDS:
            self.assertIsNone(data[name])

    def test_confirmed_write_keeps_uncertain_flag(self) -> None:
        store = _store()
        store.mark_uncertain("FAKE-1")
        updated = store.apply_confirmed(
            "FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: replace(s, mode="sun")
        )
        self.assertEqual(updated.version, 1)
        self.assertEqual(updated.mode, "sun")
        self.assertIs(updated.uncertain, True)

    def test_apply_cannot_change_uncertain(self) -> None:
        store = _store()
        original = store.get("FAKE-1")
        with self.assertRaises(StatusWriteError):
            store.apply_confirmed(
                "FAKE-1", command_id="cmd-1", expected_version=0, apply=lambda s: replace(s, uncertain=True)
            )
        self.assertEqual(store.get("FAKE-1"), original)
        self.assertEqual(store.get("FAKE-1").version, 0)

    def test_mark_uncertain_rejects_unknown_satellite_and_reentrant_call(self) -> None:
        store = _store()
        original = store.get("FAKE-1")
        with self.assertRaises(KeyError):
            store.mark_uncertain("FAKE-2")

        def reenter(status: SatelliteStatus) -> SatelliteStatus:
            store.mark_uncertain("FAKE-1")
            return status

        with self.assertRaises(StatusWriteError):
            store.apply_confirmed("FAKE-1", command_id="cmd-1", expected_version=0, apply=reenter)
        self.assertEqual(store.get("FAKE-1"), original)

    def test_store_has_no_other_write_path(self) -> None:
        public = {
            name
            for name in dir(SatelliteStatusStore)
            if not name.startswith("_") and callable(getattr(SatelliteStatusStore, name))
        }
        self.assertEqual(public, {"register", "get", "apply_confirmed", "mark_uncertain"})

    def test_existing_satellite_members_remain(self) -> None:
        for name in ("observe", "tool", "act"):
            self.assertTrue(hasattr(simulation.Satellite, name), name)
        for name in ("observe", "find_passes", "tool", "act"):
            self.assertTrue(hasattr(simulation.Simulation, name), name)


if __name__ == "__main__":
    unittest.main()
