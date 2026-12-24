"""Planning across more than one ground station. No AWS, no network."""

from __future__ import annotations

import json
import unittest
from datetime import timedelta
from typing import Any
from unittest import mock

from strands_orbits.errors import ConfigError
from strands_orbits.gateway_lambda import Refused, Tools
from strands_orbits.grants import MemoryGrants, grant_key, new_grant, utc_text
from strands_orbits.groundstation import GroundStationError, GroundStationSettings, ground_station_tool
from tests.test_groundstation import (
    NOW,
    PROFILE_ARN,
    SAT_ARN,
    FakeEc2,
    FakeGroundStation,
    FakeS3,
    FakeScheduler,
    make_tasker,
    settings,
    sub_point_box,
)

OHIO = NOW + timedelta(hours=3)
OREGON = NOW + timedelta(hours=7)


def window_at(station: str, start: Any, minutes: int = 9) -> dict[str, Any]:
    return {
        "startTime": start,
        "endTime": start + timedelta(minutes=minutes),
        "maximumElevation": {"value": 50.0, "unit": "DEGREE_ANGLE"},
        "groundStation": station,
    }


class StationFake(FakeGroundStation):
    """Answers each station with its own windows, and can fail one station."""

    def __init__(self, windows: list[dict[str, Any]], fail: tuple[str, ...] = (), pending: int = 0) -> None:
        super().__init__(windows, pending=pending)
        self.asked: list[str] = []
        self.fail = fail

    def list_contacts(self, **kw: Any) -> dict[str, Any]:
        if kw["statusList"] == ["AVAILABLE"]:
            station = kw["groundStation"]
            self.asked.append(station)
            if station in self.fail:
                raise RuntimeError("denied")
            return {
                "contactList": [
                    w
                    for w in self.windows
                    if w["groundStation"] == station
                    and w["startTime"] < kw["endTime"]
                    and w["endTime"] > kw["startTime"]
                ]
            }
        return super().list_contacts(**kw)


def two_station_cfg(**changes: Any) -> GroundStationSettings:
    return settings(extra_stations=("Oregon 1",), **changes)


class SettingsTest(unittest.TestCase):
    def test_the_primary_comes_first_and_repeats_are_dropped(self) -> None:
        cfg = settings(extra_stations=("Oregon 1", "Ohio 1", "Oregon 1", "Stockholm 1"))
        self.assertEqual(cfg.stations, ("Ohio 1", "Oregon 1", "Stockholm 1"))

    def test_the_default_is_one_station(self) -> None:
        self.assertEqual(settings().stations, ("Ohio 1",))

    def test_environment_list(self) -> None:
        env = {"ORBITS_GS_MISSION_PROFILE_ARN": PROFILE_ARN, "ORBITS_GS_EXTRA_STATIONS": "Oregon 1, Stockholm 1 ,"}
        self.assertEqual(GroundStationSettings.from_env(env).stations, ("Ohio 1", "Oregon 1", "Stockholm 1"))

    def test_bad_names_and_too_many_stations_are_refused(self) -> None:
        with self.assertRaises(ConfigError):
            settings(extra_stations=("Oregon 1; drop",))
        with self.assertRaises(ConfigError):
            settings(extra_stations=tuple(f"S{i}" for i in range(6)))


class PlanTest(unittest.TestCase):
    def tasker(self, gs: StationFake) -> Any:
        return make_tasker(gs, cfg=two_station_cfg())[0]

    def test_the_best_station_for_a_region_is_the_one_that_sees_it(self) -> None:
        gs = StationFake([window_at("Ohio 1", OHIO), window_at("Oregon 1", OREGON)])
        tasker = self.tasker(gs)
        region = sub_point_box(tasker, OREGON + timedelta(minutes=4))
        found = tasker.plan(region, hours=24)
        self.assertEqual(sorted(gs.asked), ["Ohio 1", "Oregon 1"])
        self.assertEqual([c.ground_station for c in found], ["Oregon 1"])

    def test_candidates_from_two_stations_get_different_ids(self) -> None:
        gs = StationFake([window_at("Ohio 1", OHIO), window_at("Oregon 1", OHIO)])
        tasker = self.tasker(gs)
        found = tasker.plan(sub_point_box(tasker, OHIO + timedelta(minutes=4)), hours=24)
        self.assertEqual({c.ground_station for c in found}, {"Ohio 1", "Oregon 1"})
        self.assertEqual(len({c.candidate_id for c in found}), 2)

    def test_one_unreachable_station_does_not_hide_the_others(self) -> None:
        gs = StationFake([window_at("Ohio 1", OHIO)], fail=("Oregon 1",))
        tasker = self.tasker(gs)
        region = json.dumps(sub_point_box(tasker, OHIO + timedelta(minutes=4)).as_list())
        out = ground_station_tool(tasker)(action="plan", region_json=region, hours_ahead=24)
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["stations_not_queried"], {"Oregon 1": "RuntimeError"})

    def test_when_no_station_answers_planning_fails_loudly(self) -> None:
        gs = StationFake([], fail=("Ohio 1", "Oregon 1"))
        tasker = self.tasker(gs)
        with self.assertRaises(GroundStationError):
            tasker.plan(sub_point_box(tasker, OHIO), hours=24)

    def test_with_one_station_an_aws_error_still_surfaces(self) -> None:
        gs = StationFake([], fail=("Ohio 1",))
        tasker = make_tasker(gs)[0]
        with self.assertRaises(RuntimeError):
            tasker.plan(sub_point_box(tasker, OHIO), hours=24)

    def test_describe_lists_every_station(self) -> None:
        self.assertEqual(self.tasker(StationFake([])).describe()["ground_stations"], ["Ohio 1", "Oregon 1"])


class ReserveTest(unittest.TestCase):
    def planned(self, gs: StationFake, station_start: Any) -> tuple[Any, Any, str]:
        tasker, _c, approver = make_tasker(gs, cfg=two_station_cfg())
        found = tasker.plan(sub_point_box(tasker, station_start + timedelta(minutes=4)), hours=24)
        return tasker, approver, found[0].candidate_id

    def test_reserving_at_the_second_station_books_that_station_and_warns(self) -> None:
        gs = StationFake([window_at("Oregon 1", OREGON)])
        tasker, approver, cid = self.planned(gs, OREGON)
        self.assertEqual(tasker.reserve(cid)["status"], "reserved")
        self.assertEqual(gs.reserved[0]["groundStation"], "Oregon 1")
        self.assertIn("NOT the primary station", approver.calls[0][0])
        self.assertIn("Oregon 1", approver.calls[0][0])

    def test_the_primary_station_gets_no_warning(self) -> None:
        gs = StationFake([window_at("Ohio 1", OHIO)])
        tasker, approver, cid = self.planned(gs, OHIO)
        tasker.reserve(cid)
        self.assertNotIn("NOT the primary", approver.calls[0][0])

    def test_the_window_is_rechecked_at_its_own_station(self) -> None:
        gs = StationFake([window_at("Oregon 1", OREGON)])
        tasker, _a, cid = self.planned(gs, OREGON)
        gs.windows = []
        with self.assertRaises(GroundStationError):
            tasker.reserve(cid)
        self.assertEqual(gs.reserved, [])

    def test_the_pending_cap_counts_every_station(self) -> None:
        gs = StationFake([window_at("Oregon 1", OREGON)], pending=2)  # 2 at each of 2 stations = 4
        tasker, _a, cid = self.planned(gs, OREGON)
        with self.assertRaises(GroundStationError):
            tasker.reserve(cid)
        self.assertEqual(gs.reserved, [])


class LambdaStationsTest(unittest.TestCase):
    ENV = {
        "MISSION_PROFILE_ARN": PROFILE_ARN,
        "SATELLITE_ARN": SAT_ARN,
        "GROUND_STATION": "Ohio 1",
        "GROUND_STATIONS": "Ohio 1,Oregon 1",
        "REQUIRE_MANAGED_DEMOD": "false",
        "REQUIRE_PURCHASING_SWITCH": "false",
        "CONTACT_RATE_USD_PER_MINUTE": "3",
    }

    def tools(self, store: MemoryGrants, gs: FakeGroundStation | None = None, **env: str) -> tuple[Tools, Any]:
        gs = gs or FakeGroundStation()
        with mock.patch.dict("os.environ", {**self.ENV, **env}):
            return Tools(store, gs, FakeScheduler(), FakeEc2(), s3=FakeS3(), now=lambda: NOW), gs

    def args(self, station: str) -> dict[str, str]:
        return {"ground_station": station, "start": utc_text(OREGON), "end": utc_text(OREGON + timedelta(minutes=9))}

    def grant(self, store: MemoryGrants, station: str) -> None:
        a = self.args(station)
        key = grant_key(station, a["start"], a["end"], PROFILE_ARN, 43013)
        store.put(new_grant(key, "alex", "d" * 32, ttl_seconds=600, clock=lambda: NOW.timestamp()))

    def test_an_allowed_second_station_books_with_its_own_grant(self) -> None:
        store = MemoryGrants()
        self.grant(store, "Oregon 1")
        tools, gs = self.tools(store)
        self.assertEqual(tools.reserve_contact(self.args("Oregon 1"))["status"], "reserved")
        self.assertEqual(gs.reserved[0]["groundStation"], "Oregon 1")

    def test_a_grant_for_one_station_does_not_book_another(self) -> None:
        store = MemoryGrants()
        self.grant(store, "Ohio 1")
        tools, gs = self.tools(store)
        with self.assertRaises(Refused):
            tools.reserve_contact(self.args("Oregon 1"))
        self.assertEqual(gs.reserved, [])

    def test_a_station_that_is_not_listed_is_refused(self) -> None:
        store = MemoryGrants()
        self.grant(store, "Stockholm 1")
        tools, gs = self.tools(store)
        with self.assertRaises(Refused):
            tools.reserve_contact(self.args("Stockholm 1"))
        self.assertEqual(gs.reserved, [])

    def test_without_a_list_only_the_primary_station_works(self) -> None:
        store = MemoryGrants()
        self.grant(store, "Oregon 1")
        tools, _gs = self.tools(store, GROUND_STATIONS="")
        with self.assertRaises(Refused):
            tools.reserve_contact(self.args("Oregon 1"))

    def test_the_pending_cap_counts_every_station(self) -> None:
        store = MemoryGrants()
        self.grant(store, "Oregon 1")
        tools, gs = self.tools(store, FakeGroundStation(pending=2))
        with self.assertRaises(Refused):
            tools.reserve_contact(self.args("Oregon 1"))
        self.assertEqual(gs.reserved, [])


if __name__ == "__main__":
    unittest.main()
