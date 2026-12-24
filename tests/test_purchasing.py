from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from strands_orbits.grants import MemoryGrants
from strands_orbits.groundstation import GroundStationError
from strands_orbits.imagery import ImageryError
from strands_orbits.purchasing import (
    LocalSwitch,
    PurchasingError,
    require_on,
    require_price,
    require_rate,
    status_from_store,
    turn_off_in_store,
    turn_on_in_store,
    warning,
)
from tests.test_groundstation import FakeGroundStation, make_tasker, settings


class StoreSwitchTest(unittest.TestCase):
    def test_it_is_off_until_a_person_turns_it_on_and_it_expires(self) -> None:
        store = MemoryGrants()
        self.assertFalse(status_from_store(store, 1000).enabled)
        turn_on_in_store(store, "alex", 30, clock=lambda: 1000)
        self.assertTrue(status_from_store(store, 1001).enabled)
        self.assertFalse(status_from_store(store, 1000 + 31 * 60).enabled)

    def test_off_takes_effect_at_once(self) -> None:
        store = MemoryGrants()
        turn_on_in_store(store, "alex", 30, clock=lambda: 1000)
        turn_off_in_store(store, "alex", clock=lambda: 1010)
        self.assertFalse(status_from_store(store, 1011).enabled)

    def test_it_cannot_stay_on_for_more_than_four_hours(self) -> None:
        with self.assertRaises(PurchasingError):
            turn_on_in_store(MemoryGrants(), "alex", 241)
        with self.assertRaises(PurchasingError):
            turn_on_in_store(MemoryGrants(), "alex", 0)


class LocalSwitchTest(unittest.TestCase):
    def test_the_local_file_follows_on_off_and_expiry(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            now = [1000.0]
            switch = LocalSwitch(Path(folder) / "p.json", clock=lambda: now[0])
            self.assertFalse(switch.status().enabled)
            switch.on(10)
            self.assertTrue(switch.status().enabled)
            now[0] += 11 * 60
            self.assertFalse(switch.status().enabled)
            switch.on(10)
            switch.off()
            self.assertFalse(switch.status().enabled)

    def test_a_broken_file_means_off(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "p.json"
            path.write_text("not json")
            self.assertFalse(LocalSwitch(path).status().enabled)


class PriceTest(unittest.TestCase):
    def test_an_unknown_price_is_refused(self) -> None:
        for bad in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(PurchasingError):
                require_price(bad, "x")

    def test_off_is_refused_with_the_command_to_turn_it_on(self) -> None:
        with self.assertRaises(PurchasingError) as caught:
            require_on(LocalSwitch(Path("/nonexistent/p.json")).status(), "an order")
        self.assertIn("strands-orbits purchasing on", str(caught.exception))

    def test_the_warning_states_the_price(self) -> None:
        self.assertIn("$12.50", warning("This order", 12.5))
        self.assertIn("COST WARNING", warning("This order", 12.5))


class RateLimitTest(unittest.TestCase):
    def test_a_rate_above_twelve_dollars_a_minute_is_refused(self) -> None:
        self.assertEqual(require_rate(12.0), 12.0)
        self.assertEqual(require_rate(0.0), 0.0)
        for bad in (12.01, 120.0, -1.0, float("nan"), float("inf")):
            with self.assertRaises(PurchasingError):
                require_rate(bad)

    def test_the_settings_refuse_a_rate_above_the_limit(self) -> None:
        from strands_orbits.errors import ConfigError

        with self.assertRaises(ConfigError):
            settings(contact_rate_usd_per_minute=12.5)
        self.assertEqual(settings(contact_rate_usd_per_minute=12.0).contact_rate_usd_per_minute, 12.0)


class TaskerGateTest(unittest.TestCase):
    def tasker(self, **changes: object) -> tuple[object, FakeGroundStation]:
        gs = FakeGroundStation()
        tasker, _clients, _approver = make_tasker(gs, cfg=settings(**changes))
        return tasker, gs

    def test_switch_off_refuses_before_anyone_is_asked(self) -> None:
        tasker, gs = self.tasker()
        with tempfile.TemporaryDirectory() as folder:
            tasker.purchasing = LocalSwitch(Path(folder) / "p.json")  # type: ignore[attr-defined]
            with self.assertRaises(GroundStationError) as caught:
                tasker._purchase_gate(9)  # type: ignore[attr-defined]
            self.assertIn("purchasing is off", str(caught.exception))
        self.assertEqual(gs.reserved, [])

    def test_an_unset_rate_means_no_price_and_no_purchase(self) -> None:
        tasker, _gs = self.tasker(contact_rate_usd_per_minute=0.0)
        with self.assertRaises(GroundStationError) as caught:
            tasker._purchase_gate(9)  # type: ignore[attr-defined]
        self.assertIn("price", str(caught.exception))

    def test_a_part_minute_is_billed_as_a_whole_minute(self) -> None:
        tasker, _gs = self.tasker()
        self.assertEqual(tasker._purchase_gate(9.2), 30.0)  # type: ignore[attr-defined]

    def test_the_gate_returns_the_price(self) -> None:
        tasker, _gs = self.tasker()
        self.assertEqual(tasker._purchase_gate(9), 27.0)  # type: ignore[attr-defined]


class ImageryGateTest(unittest.TestCase):
    def test_an_order_is_refused_while_the_switch_is_off(self) -> None:
        from strands_orbits.imagery import ImageryDesk

        with tempfile.TemporaryDirectory() as folder:
            desk = ImageryDesk({}, object(), max_usd=100, purchasing=LocalSwitch(Path(folder) / "p.json"))
            with self.assertRaises(ImageryError) as caught:
                desk.order("anyone", object())  # type: ignore[arg-type]
            self.assertIn("purchasing is off", str(caught.exception))
