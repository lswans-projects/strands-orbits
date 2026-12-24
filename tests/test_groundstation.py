"""Live Ground Station tasking, tested with fake AWS clients, a fake approver and a fake orbit. No network."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

from strands_orbits import TLE, FeedRejected
from strands_orbits.errors import ConfigError
from strands_orbits.groundstation import (
    AwsClients,
    ContactTasker,
    GroundStationError,
    GroundStationSettings,
    Region,
    TerminalApprover,
    build_tasker,
    great_circle_km,
    ground_station_tool,
    trim_window,
    verify_downlink_only,
)
from strands_orbits.purchasing import PurchasingStatus

ACCOUNT = "111122223333"
PROFILE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
PROFILE_ARN = f"arn:aws:groundstation:us-east-2:{ACCOUNT}:mission-profile/{PROFILE_ID}"
SAT_ARN = f"arn:aws:groundstation::{ACCOUNT}:satellite/1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/orbits-scheduler"
INSTANCE = "i-0123456789abcdef0"
NOW = datetime(2024, 1, 1, 13, 0, tzinfo=UTC)
CONTACT_ID = "11111111-2222-3333-4444-555555555555"


def config(name: str) -> str:
    return f"arn:aws:groundstation:us-east-2:{ACCOUNT}:config/{name}/2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e6f"


GOOD_PROFILE = {
    "name": "fake",
    "minimumViableContactDurationSeconds": 180,
    "contactPrePassDurationSeconds": 240,
    "contactPostPassDurationSeconds": 180,
    "dataflowEdges": [
        [config("antenna-downlink-demod-decode"), config("dataflow-endpoint")],
        [config("antenna-downlink"), config("s3-recording")],
    ],
}


def fake_tle(norad: int = 43013) -> TLE:
    """A scrambled but well-formed TLE with the wanted catalog number and a correct checksum."""

    def checksum(body: str) -> str:
        return str(sum(int(c) if c.isdigit() else 1 if c == "-" else 0 for c in body) % 10)

    one = f"1 {norad:05d}U 00000A   24001.50000000  .00000000  00000-0  00000-0 0  999"
    two = f"2 {norad:05d}  98.7000  10.0000 0001000  20.0000  30.0000 14.20000000    1"
    return TLE(one + checksum(one), two + checksum(two))


def settings(**changes: Any) -> GroundStationSettings:
    base: dict[str, Any] = {
        "mission_profile_arn": PROFILE_ARN,
        "receiver_instance_id": INSTANCE,
        "scheduler_role_arn": ROLE_ARN,
        "pipeline_rule_name": "jpss1-pipeline-ContactCompletedRule",
        "pipeline_state_machine_arn": f"arn:aws:states:us-east-2:{ACCOUNT}:stateMachine:jpss1-pipeline",
        "live": True,
        "contact_rate_usd_per_minute": 3.0,
    }
    base.update(changes)
    return GroundStationSettings(**base)


class FakeGroundStation:
    def __init__(
        self, windows: list[dict[str, Any]] | None = None, pending: int = 0, profile: dict[str, Any] | None = None
    ):
        self.windows = windows or []
        self.pending = pending
        self.profile = profile or GOOD_PROFILE
        self.reserved: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self.tags: dict[str, str] = {}

    def list_contacts(self, **kw: Any) -> dict[str, Any]:
        if kw["statusList"] == ["AVAILABLE"]:
            return {
                "contactList": [
                    w for w in self.windows if w["startTime"] < kw["endTime"] and w["endTime"] > kw["startTime"]
                ]
            }
        return {"contactList": [{"contactId": str(i)} for i in range(self.pending)]}

    def get_mission_profile(self, missionProfileId: str) -> dict[str, Any]:
        if missionProfileId != PROFILE_ID:
            raise KeyError(missionProfileId)
        return self.profile

    def get_config(self, configType: str, configId: str) -> dict[str, Any]:
        bucket = "aws-groundstation-demod-test"
        return {
            "configData": {
                "s3RecordingConfig": {
                    "bucketArn": f"arn:aws:s3:::{bucket}",
                    "roleArn": f"arn:aws:iam::{ACCOUNT}:role/r",
                }
            }
        }

    def list_satellites(self, **kw: Any) -> dict[str, Any]:
        return {"satellites": [{"noradSatelliteID": 43013, "satelliteArn": SAT_ARN}]}

    def reserve_contact(self, **kw: Any) -> dict[str, Any]:
        self.reserved.append(kw)
        self.tags = kw["tags"]
        return {"contactId": CONTACT_ID}

    def describe_contact(self, contactId: str) -> dict[str, Any]:
        return {
            "contactId": contactId,
            "contactStatus": "SCHEDULED",
            "startTime": NOW + timedelta(hours=3),
            "endTime": NOW + timedelta(hours=3, minutes=9),
            "tags": self.tags,
        }

    def cancel_contact(self, contactId: str) -> dict[str, Any]:
        self.cancelled.append(contactId)
        return {"contactId": contactId}


class FakeScheduler:
    def __init__(self, fail: bool = False):
        self.created: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.fail = fail

    def create_schedule(self, **kw: Any) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("scheduler down")
        self.created.append(kw)
        return {}

    def delete_schedule(self, Name: str, GroupName: str) -> dict[str, Any]:
        self.deleted.append(Name)
        return {}


class SwitchOn:
    """A purchasing switch that is on, so the tests reach the approval step."""

    def status(self) -> PurchasingStatus:
        return PurchasingStatus(True, "purchasing is on")


class FakeS3:
    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        return {}


class FakeEc2:
    def __init__(self) -> None:
        self.started: list[str] = []

    def describe_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        return {"Reservations": [{"Instances": [{"InstanceType": "m5.4xlarge", "State": {"Name": "stopped"}}]}]}

    def start_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        self.started.extend(InstanceIds)
        return {}


class FakeEvents:
    def __init__(self) -> None:
        self.enabled: list[str] = []

    def enable_rule(self, Name: str) -> dict[str, Any]:
        self.enabled.append(Name)
        return {}


class FakeSfn:
    def list_executions(self, **kw: Any) -> dict[str, Any]:
        return {"executions": [{"executionArn": "arn:run1", "name": "run1", "status": "SUCCEEDED", "startDate": NOW}]}

    def describe_execution(self, executionArn: str) -> dict[str, Any]:
        return {"input": json.dumps({"contactId": CONTACT_ID, "phase3": "nodd"})}


class ScriptedApprover:
    def __init__(self, decision: str | None = "alex") -> None:
        self.decision = decision
        self.calls: list[tuple[str, str, int]] = []

    def approve(self, summary: str, code: str, ttl_seconds: int) -> str | None:
        self.calls.append((summary, code, ttl_seconds))
        return self.decision


def window(start: datetime, minutes: int = 9, elevation: float = 40.0) -> dict[str, Any]:
    return {
        "startTime": start,
        "endTime": start + timedelta(minutes=minutes),
        "maximumElevation": {"value": elevation, "unit": "DEGREE_ANGLE"},
        "groundStation": "Ohio 1",
    }


def make_tasker(
    gs: FakeGroundStation,
    *,
    approver: ScriptedApprover | None = None,
    cfg: GroundStationSettings | None = None,
    scheduler: FakeScheduler | None = None,
    now: datetime = NOW,
) -> tuple[ContactTasker, AwsClients, ScriptedApprover]:
    clients = AwsClients(gs, scheduler or FakeScheduler(), FakeEc2(), FakeEvents(), FakeSfn(), FakeS3())
    chosen = approver or ScriptedApprover()
    tasker = build_tasker(cfg or settings(), approver=chosen, clients=clients, tle=fake_tle(), now=lambda: now)
    tasker.purchasing = SwitchOn()
    return tasker, clients, chosen


def sub_point_box(tasker: ContactTasker, when: datetime, half_degrees: float = 3.0) -> Region:
    from strands_orbits.groundstation import _itrs
    from strands_orbits.viz.geodetic import ecef_to_geodetic

    point = ecef_to_geodetic(_itrs(tasker.planner.sim.observe(tasker.planner.satellite, when)))
    lat, lon = point.latitude_deg, point.longitude_deg
    return Region(lon - half_degrees, lat - half_degrees, lon + half_degrees, lat + half_degrees)


class SettingsAndGuardsTest(unittest.TestCase):
    def test_orbit_feed_retries_are_reported_on_the_terminal(self) -> None:
        class FlakyFetcher:
            def __init__(self) -> None:
                self.calls = 0

            def fetch(self, url):
                self.calls += 1
                if self.calls < 3:
                    raise FeedRejected("secure transport failed", host="celestrak.org")
                return type("Result", (), {"records": (fake_tle(),)})()

        fetcher = FlakyFetcher()
        messages = []
        clients = AwsClients(FakeGroundStation(), FakeScheduler(), FakeEc2(), FakeEvents(), FakeSfn(), FakeS3())
        with mock.patch("strands_orbits.fetcher.time.sleep", lambda _seconds: None):
            build_tasker(settings(), clients=clients, fetcher=fetcher, status=messages.append)
        self.assertEqual(fetcher.calls, 3)
        self.assertEqual(len(messages), 2)
        self.assertIn("retrying in 1s (attempt 2/3)", messages[0])
        self.assertIn("retrying in 2s (attempt 3/3)", messages[1])

    def test_settings_refuse_unreviewed_resources(self) -> None:
        with self.assertRaises(ConfigError):
            settings(mission_profile_arn="arn:aws:s3:::bucket")
        with self.assertRaises(ConfigError):
            settings(norad_id=25544, allowed_norad_ids=(25544,))
        with self.assertRaises(ConfigError):
            settings(receiver_instance_id=INSTANCE, scheduler_role_arn="")
        with self.assertRaises(ConfigError):
            settings(geonemo_url="http://10.0.0.5:8101")
        with self.assertRaises(ConfigError):
            settings(max_contact_seconds=7200)
        self.assertEqual(settings(geonemo_url="http://127.0.0.1:8101").geonemo_url, "http://127.0.0.1:8101")

    def test_from_env_is_off_unless_live_is_set(self) -> None:
        env = {"ORBITS_GS_MISSION_PROFILE_ARN": PROFILE_ARN}
        self.assertFalse(GroundStationSettings.from_env(env).live)
        self.assertTrue(GroundStationSettings.from_env({**env, "ORBITS_GS_LIVE": "true"}).live)
        with self.assertRaises(ConfigError):
            GroundStationSettings.from_env({})

    def test_only_a_plain_downlink_mission_profile_is_accepted(self) -> None:
        verify_downlink_only(GOOD_PROFILE)
        uplink = {"dataflowEdges": [[config("antenna-uplink"), config("dataflow-endpoint")]]}
        with self.assertRaisesRegex(GroundStationError, "uplink"):
            verify_downlink_only(uplink)
        with self.assertRaisesRegex(GroundStationError, "not reviewed"):
            verify_downlink_only({"dataflowEdges": [[config("antenna-downlink"), config("something-new")]]})
        with self.assertRaisesRegex(GroundStationError, "no antenna downlink"):
            verify_downlink_only({"dataflowEdges": [[config("dataflow-endpoint"), config("s3-recording")]]})
        with self.assertRaises(GroundStationError):
            verify_downlink_only({"dataflowEdges": []})
        with self.assertRaises(GroundStationError):
            verify_downlink_only({"dataflowEdges": [["not-an-arn", config("dataflow-endpoint")]]})

    def test_a_tasker_will_not_build_for_an_uplink_profile_or_the_wrong_satellite(self) -> None:
        uplink = {"dataflowEdges": [[config("antenna-uplink-echo"), config("dataflow-endpoint")]]}
        bad = AwsClients(
            FakeGroundStation(profile=uplink), FakeScheduler(), FakeEc2(), FakeEvents(), FakeSfn(), FakeS3()
        )
        with self.assertRaises(GroundStationError):
            build_tasker(settings(), approver=ScriptedApprover(), clients=bad, tle=fake_tle())
        good = AwsClients(FakeGroundStation(), FakeScheduler(), FakeEc2(), FakeEvents(), FakeSfn(), FakeS3())
        with self.assertRaisesRegex(GroundStationError, "different satellite"):
            build_tasker(settings(), approver=ScriptedApprover(), clients=good, tle=fake_tle(25544))

    def test_region_validation_and_geometry(self) -> None:
        self.assertEqual(len(Region(-90, 38, -80, 43).sample_points()), 25)
        for bad in ("[1,2,3]", "[-90,43,-80,38]", "[-200,0,0,10]", "[-170,-60,0,10]", "not json", '["a",1,2,3]'):
            with self.assertRaises(ValueError):
                Region.from_json(bad)
        self.assertAlmostEqual(great_circle_km(0, 0, 0, 1), 111.19, delta=0.5)

    def test_trim_window_centres_and_respects_the_minimum(self) -> None:
        start = NOW
        end = NOW + timedelta(minutes=12)
        left, right = trim_window(start, end, 300, 180)
        self.assertEqual((right - left).total_seconds(), 300)
        self.assertEqual(left, start + timedelta(minutes=3.5))
        self.assertEqual(
            trim_window(start, end, 60, 180)[1] - trim_window(start, end, 60, 180)[0], timedelta(seconds=180)
        )
        with self.assertRaises(GroundStationError):
            trim_window(start, start + timedelta(seconds=100), 300, 180)


class PlannerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.start = NOW + timedelta(hours=3)
        self.gs = FakeGroundStation([window(self.start), window(NOW + timedelta(hours=9), elevation=70)])
        self.tasker, self.clients, self.approver = make_tasker(self.gs)

    def test_a_region_under_the_track_gets_full_coverage_and_a_far_one_none(self) -> None:
        under = sub_point_box(self.tasker, self.start + timedelta(minutes=4))
        found = self.tasker.plan(under, hours=24)
        self.assertTrue(found)
        self.assertEqual(found[0].coverage_fraction, 1.0)
        info = found[0].as_dict()
        self.assertEqual(info["window_source"], "aws-groundstation:ListContacts(AVAILABLE)")
        self.assertIn("model estimate", info["note"])
        self.assertTrue(info["candidate_id"].startswith("cand-"))
        far = Region(under.west + 120, -10, under.west + 125, -5)
        self.assertEqual(self.tasker.plan(far, hours=24), [])

    def test_planning_needs_live_mode_and_a_sane_horizon(self) -> None:
        tasker, _c, _a = make_tasker(self.gs, cfg=settings(live=False))
        with self.assertRaisesRegex(GroundStationError, "ORBITS_GS_LIVE"):
            tasker.plan(Region(-90, 38, -80, 43))
        with self.assertRaises(GroundStationError):
            self.tasker.plan(Region(-90, 38, -80, 43), hours=500)

    def test_windows_are_trimmed_to_the_configured_maximum(self) -> None:
        tasker, _c, _a = make_tasker(self.gs, cfg=settings(max_contact_seconds=300))
        found = tasker.plan(sub_point_box(tasker, self.start + timedelta(minutes=4)), hours=24)
        self.assertEqual(int((found[0].end - found[0].start).total_seconds()), 300)


class ReserveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.start = NOW + timedelta(hours=3)
        self.gs = FakeGroundStation([window(self.start)])
        self.scheduler = FakeScheduler()

    def planned(self, **kw: Any) -> tuple[ContactTasker, AwsClients, ScriptedApprover, str]:
        tasker, clients, approver = make_tasker(self.gs, scheduler=self.scheduler, **kw)
        found = tasker.plan(sub_point_box(tasker, self.start + timedelta(minutes=4)), hours=24)
        return tasker, clients, approver, found[0].candidate_id

    def test_without_approval_nothing_is_reserved(self) -> None:
        tasker, _c, approver, cid = self.planned(approver=ScriptedApprover(None))
        result = tasker.reserve(cid)
        self.assertEqual(result["status"], "denied")
        self.assertEqual(self.gs.reserved, [])
        self.assertEqual(self.scheduler.created, [])
        self.assertEqual(len(approver.calls), 1)

    def test_an_approved_reservation_books_the_contact_and_schedules_the_receiver(self) -> None:
        tasker, clients, approver, cid = self.planned()
        result = tasker.reserve(cid, requested_by="alex", enable_pipeline_rule=True)
        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["contact_id"], CONTACT_ID)
        (booked,) = self.gs.reserved
        self.assertEqual(booked["missionProfileArn"], PROFILE_ARN)
        self.assertEqual(booked["satelliteArn"], SAT_ARN)
        self.assertEqual(booked["groundStation"], "Ohio 1")
        self.assertEqual(booked["tags"]["orbits-approved-by"], "alex")
        summary, code, ttl = approver.calls[0]
        self.assertEqual(len(code), 6)
        self.assertIn("downlink only", summary)
        self.assertIn("COST WARNING", summary)
        self.assertIn("$27.00", summary)
        self.assertIn("ENABLE EventBridge rule", summary)
        self.assertIn("m5.4xlarge", summary)
        start_schedule, stop_schedule = self.scheduler.created
        self.assertTrue(start_schedule["Target"]["Arn"].endswith(":ec2:startInstances"))
        self.assertTrue(stop_schedule["Target"]["Arn"].endswith(":ec2:stopInstances"))
        self.assertEqual(start_schedule["Target"]["RoleArn"], ROLE_ARN)
        self.assertEqual(json.loads(start_schedule["Target"]["Input"]), {"InstanceIds": [INSTANCE]})
        # receiver starts 240 s pre-pass + 15 min before the contact, stops 180 s + 25 min after
        self.assertEqual(
            start_schedule["ScheduleExpression"],
            "at(" + (booked["startTime"] - timedelta(seconds=240, minutes=15)).strftime("%Y-%m-%dT%H:%M:%S") + ")",
        )
        self.assertEqual(
            stop_schedule["ScheduleExpression"],
            "at(" + (booked["endTime"] + timedelta(seconds=180, minutes=25)).strftime("%Y-%m-%dT%H:%M:%S") + ")",
        )
        self.assertEqual(clients.events.enabled, ["jpss1-pipeline-ContactCompletedRule"])  # type: ignore[attr-defined]
        self.assertEqual(result["pipeline_rule"], "ENABLED")

    def test_the_rule_is_left_alone_unless_the_human_was_asked(self) -> None:
        tasker, clients, approver, cid = self.planned()
        tasker.reserve(cid)
        self.assertEqual(clients.events.enabled, [])  # type: ignore[attr-defined]
        self.assertNotIn("ENABLE", approver.calls[0][0])

    def test_the_approval_code_changes_with_the_request(self) -> None:
        tasker, _c, approver, cid = self.planned()
        tasker.reserve(cid, enable_pipeline_rule=False)
        tasker.reserve(cid, enable_pipeline_rule=True)
        self.assertNotEqual(approver.calls[0][1], approver.calls[1][1])

    def test_a_scheduling_failure_cancels_the_paid_contact(self) -> None:
        self.scheduler = FakeScheduler(fail=True)
        tasker, _c, _a, cid = self.planned()
        with self.assertRaisesRegex(GroundStationError, "cancelled because setup failed"):
            tasker.reserve(cid)
        self.assertEqual(self.gs.cancelled, [CONTACT_ID])

    def test_stale_unknown_or_unavailable_requests_are_refused(self) -> None:
        tasker, _c, _a, cid = self.planned()
        with self.assertRaisesRegex(GroundStationError, "unknown or expired"):
            tasker.reserve("cand-doesnotexist")
        self.gs.windows.clear()
        with self.assertRaisesRegex(GroundStationError, "no longer available"):
            tasker.reserve(cid)
        self.assertEqual(self.gs.reserved, [])

    def test_candidates_expire(self) -> None:
        clock = [NOW]
        tasker, _c, _a = make_tasker(self.gs, scheduler=self.scheduler)
        tasker.now = lambda: clock[0]
        found = tasker.plan(sub_point_box(tasker, self.start + timedelta(minutes=4)), hours=24)
        clock[0] = NOW + timedelta(minutes=45)
        with self.assertRaisesRegex(GroundStationError, "expired"):
            tasker.reserve(found[0].candidate_id)

    def test_the_pending_contact_limit_is_enforced_from_aws(self) -> None:
        self.gs.pending = 3
        tasker, _c, _a, cid = self.planned()
        with self.assertRaisesRegex(GroundStationError, "pending contacts"):
            tasker.reserve(cid)
        self.assertEqual(self.gs.reserved, [])

    def test_a_contact_that_starts_in_a_minute_is_refused(self) -> None:
        soon = NOW + timedelta(minutes=1)
        self.gs.windows = [window(soon)]
        tasker, _c, _a = make_tasker(self.gs, scheduler=self.scheduler)
        found = tasker.plan(sub_point_box(tasker, soon + timedelta(minutes=4)), hours=2)
        with self.assertRaisesRegex(GroundStationError, "too soon"):
            tasker.reserve(found[0].candidate_id)

    def test_a_contact_inside_the_lead_time_starts_the_receiver_now(self) -> None:
        start = NOW + timedelta(minutes=8)  # inside the 15 min lead plus the 4 min pre-pass
        self.gs.windows = [window(start)]
        tasker, clients, _a = make_tasker(self.gs, scheduler=self.scheduler)
        found = tasker.plan(sub_point_box(tasker, start + timedelta(minutes=4)), hours=2)
        result = tasker.reserve(found[0].candidate_id)
        self.assertEqual(clients.ec2.started, [INSTANCE])  # type: ignore[attr-defined]
        self.assertIn("started now", result["receiver"]["start"])
        self.assertEqual(len(self.scheduler.created), 1)  # only the stop

    def test_cancel_only_touches_contacts_this_tool_booked(self) -> None:
        tasker, _c, _a, cid = self.planned()
        tasker.reserve(cid)
        self.assertEqual(tasker.cancel(CONTACT_ID)["status"], "cancelled")
        self.assertEqual(self.gs.cancelled, [CONTACT_ID])
        self.assertEqual(len(self.scheduler.deleted), 2)
        self.gs.tags = {}
        with self.assertRaisesRegex(GroundStationError, "not reserved by Strands Orbits"):
            tasker.cancel(CONTACT_ID)
        with self.assertRaises(GroundStationError):
            tasker.cancel("../../etc/passwd")


class StatusTest(unittest.TestCase):
    def test_status_collects_contact_receiver_pipeline_and_geonemo(self) -> None:
        gs = FakeGroundStation()
        tasker, clients, _a = make_tasker(gs, cfg=settings(geonemo_url="http://127.0.0.1:8101"))
        body = json.dumps(
            {"items": [{"id": "n20_20260910_0729_I05", "metadata": {"acquired_start": "2026-09-10T07:29:10Z"}}]}
        ).encode()
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__.return_value = response
        with mock.patch("urllib.request.urlopen", return_value=response) as opened:
            out = tasker.status(CONTACT_ID)
        self.assertEqual(out["contact_status"], "SCHEDULED")
        self.assertEqual(out["receiver"], "stopped")
        self.assertEqual(out["pipeline"], {"execution": "run1", "status": "SUCCEEDED", "started": str(NOW)})
        self.assertEqual(out["geonemo"]["records"][0]["id"], "n20_20260910_0729_I05")
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:8101/v1/catalog/search")

    def test_status_surfaces_the_gkb_console_path_from_the_pipeline_output(self) -> None:
        tasker, clients, _a = make_tasker(FakeGroundStation(), cfg=settings())
        clients.stepfunctions.describe_execution = lambda **_kw: {
            "input": json.dumps({"contactId": CONTACT_ID}),
            "output": json.dumps(
                {
                    "detail": {
                        "geonemo": {
                            "gkb": {
                                "status": "PUBLISHED",
                                "response": json.dumps({"artifact_id": "gkb_TEST", "console": "/gkb/gkb_TEST"}),
                            }
                        }
                    }
                }
            ),
        }
        out = tasker.status(CONTACT_ID)
        self.assertEqual(out["pipeline"]["gkb_console"], "/gkb/gkb_TEST")
        self.assertEqual(out["pipeline"]["geonemo"]["gkb"]["status"], "PUBLISHED")

    def test_one_failing_lookup_does_not_hide_the_others(self) -> None:
        gs = FakeGroundStation()
        tasker, clients, _a = make_tasker(gs, cfg=settings(geonemo_url="http://127.0.0.1:8101"))
        with mock.patch("urllib.request.urlopen", side_effect=OSError("tunnel down")):
            out = tasker.status(CONTACT_ID)
        self.assertEqual(out["geonemo"], {"error": "OSError"})
        self.assertEqual(out["pipeline"]["status"], "SUCCEEDED")


class ToolAndApproverTest(unittest.TestCase):
    def test_the_tool_has_no_way_for_the_model_to_approve_or_command(self) -> None:
        tasker, _c, _a = make_tasker(FakeGroundStation())
        tool = ground_station_tool(tasker)
        properties = tool.tool_spec["inputSchema"]["json"]["properties"]
        self.assertFalse([name for name in properties if "approv" in name.lower()])
        self.assertNotIn("command", " ".join(properties))
        info = tool(action="describe")
        self.assertEqual(info["satellite_command_paths"], [])
        self.assertFalse(info["uplink"])

    def test_plan_then_reserve_through_the_tool(self) -> None:
        start = NOW + timedelta(hours=3)
        gs = FakeGroundStation([window(start)])
        tasker, _c, approver = make_tasker(gs)
        tool = ground_station_tool(tasker)
        region = json.dumps(sub_point_box(tasker, start + timedelta(minutes=4)).as_list())
        planned = tool(action="plan", region_json=region, hours_ahead=24)
        self.assertEqual(planned["count"], 1)
        reserved = tool(action="reserve", candidate_id=planned["candidates"][0]["candidate_id"])
        self.assertEqual(reserved["status"], "reserved")
        self.assertEqual(len(approver.calls), 1)
        status = tool(action="status", contact_id=CONTACT_ID)
        self.assertEqual(status["contact_status"], "SCHEDULED")
        with self.assertRaises(ValueError):
            tool(action="reserve")
        with self.assertRaises(ValueError):
            tool(action="send_command")

    def test_reserve_needs_an_identity_when_the_deployment_requires_one(self) -> None:
        tasker, _c, approver = make_tasker(FakeGroundStation())
        tool = ground_station_tool(tasker)
        with mock.patch.dict("os.environ", {"ORBITS_REQUIRE_IDENTITY": "1"}):
            out = tool(action="reserve", candidate_id="cand-x")
        self.assertEqual(out["status"], "denied")
        self.assertEqual(approver.calls, [])

    def test_the_terminal_approver_denies_without_a_terminal_and_on_a_wrong_code(self) -> None:
        with mock.patch("builtins.open", side_effect=OSError("no tty")):
            self.assertIsNone(TerminalApprover().approve("s", "abc123", 5))
        tty = mock.MagicMock()
        tty.__enter__.return_value = tty
        for typed, expected in (("abc123\n", "someone"), ("yes\n", None), ("\n", None)):
            tty.readline.return_value = typed
            with (
                mock.patch("builtins.open", return_value=tty),
                mock.patch("select.select", return_value=([tty], [], [])),
                mock.patch("getpass.getuser", return_value="someone"),
            ):
                self.assertEqual(TerminalApprover().approve("s", "abc123", 5), expected)
        with mock.patch("builtins.open", return_value=tty), mock.patch("select.select", return_value=([], [], [])):
            self.assertIsNone(TerminalApprover().approve("s", "abc123", 5))

    def test_terminal_approver_does_not_need_read_write_tty_mode(self) -> None:
        tty_in, tty_out = mock.MagicMock(), mock.MagicMock()
        tty_in.__enter__.return_value = tty_in
        tty_out.__enter__.return_value = tty_out
        tty_in.readline.return_value = "abc123\n"
        opened = []

        def fake_open(_path, mode="r"):
            opened.append(mode)
            if mode == "r+":
                raise OSError("read/write terminal streams are not seekable")
            return tty_in if mode == "r" else tty_out

        with (
            mock.patch("builtins.open", side_effect=fake_open),
            mock.patch("select.select", return_value=([tty_in], [], [])),
            mock.patch("getpass.getuser", return_value="someone"),
        ):
            self.assertEqual(TerminalApprover().approve("s", "abc123", 5), "someone")
        self.assertEqual(opened, ["r", "w"])


if __name__ == "__main__":
    unittest.main()


class TaskingTemplateTest(unittest.TestCase):
    """templates/ground-station-tasking.yaml: lint, and the scoping the tool relies on. Never calls AWS."""

    def test_the_template_is_lint_clean_and_scoped(self) -> None:
        from tests.test_templates import _lint, _resources, _template

        _lint("ground-station-tasking.yaml")
        text = json.dumps(_template("ground-station-tasking.yaml"))
        self.assertNotIn("uplink", text.lower())
        resources = _resources("ground-station-tasking.yaml")
        statements = resources["OperatorPolicy"]["Properties"]["PolicyDocument"]["Statement"]
        by_sid = {s["Sid"]: s for s in statements if isinstance(s, dict) and "Sid" in s}
        reserve = by_sid["ReserveOnlyApprovedTaggedContacts"]
        self.assertEqual(reserve["Condition"]["Null"]["aws:RequestTag/orbits-request"], "false")
        self.assertEqual(
            reserve["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"], ["orbits-request", "orbits-approved-by"]
        )
        cancel = by_sid["CancelOnlyContactsThisToolBooked"]
        self.assertEqual(cancel["Condition"]["Null"]["aws:ResourceTag/orbits-request"], "false")
        self.assertEqual(
            by_sid["PassOnlyTheSchedulerRole"]["Condition"]["StringEquals"]["iam:PassedToService"],
            "scheduler.amazonaws.com",
        )
        for statement in by_sid.values():
            actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
            self.assertFalse([a for a in actions if a.endswith("*")], statement["Sid"])
        role = resources["SchedulerRole"]["Properties"]
        (grant,) = role["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(sorted(grant["Action"]), ["ec2:StartInstances", "ec2:StopInstances"])
        self.assertEqual(
            role["AssumeRolePolicyDocument"]["Statement"][0]["Principal"]["Service"], "scheduler.amazonaws.com"
        )

    def test_the_tags_the_tool_sends_are_the_tags_the_policy_requires(self) -> None:
        gs = FakeGroundStation([window(NOW + timedelta(hours=3))])
        tasker, _c, _a = make_tasker(gs)
        found = tasker.plan(sub_point_box(tasker, NOW + timedelta(hours=3, minutes=4)), hours=24)
        tasker.reserve(found[0].candidate_id)
        self.assertEqual(sorted(gs.reserved[0]["tags"]), ["orbits-approved-by", "orbits-request"])


class ChatTest(unittest.TestCase):
    def test_the_chat_agent_carries_only_the_ground_station_tool_by_default(self) -> None:
        from strands.models import Model

        from strands_orbits.chat import SYSTEM_PROMPT, build_agent

        class StubModel(Model):  # a model that is never called; the test reaches the tool directly
            def update_config(self, **model_config: Any) -> None:
                return None

            def get_config(self) -> Any:
                return {}

            def structured_output(self, *args: Any, **kwargs: Any) -> Any:
                raise NotImplementedError

            def stream(self, *args: Any, **kwargs: Any) -> Any:
                raise NotImplementedError

        tasker, _c, _a = make_tasker(FakeGroundStation())
        agent = build_agent(tasker, model=StubModel())
        self.assertEqual(sorted(agent.tool_names), ["orbits_ground_station"])
        self.assertIn("no way to command a satellite", SYSTEM_PROMPT)
        self.assertEqual(agent.tool.orbits_ground_station(action="describe")["status"], "success")

    def test_a_launch_director_refuses_to_start_unless_live_mode_is_on(self) -> None:
        from strands_orbits.chat import main

        env = {"ORBITS_GS_MISSION_PROFILE_ARN": PROFILE_ARN, "ORBITS_GS_LIVE": "false"}
        with mock.patch.dict("os.environ", env):
            self.assertEqual(main(["--launch-director", "agent.py", "--msg", "hi"]), 2)

    def test_geonemo_mcp_passes_every_tool_and_stays_on_loopback(self) -> None:
        from strands_orbits.errors import ConfigError
        from strands_orbits.geonemo_mcp import mcp_client

        client = mcp_client("http://127.0.0.1:8201/mcp", "local")
        self.assertIsNone(client._tool_filters)
        for url in ("https://example.com/mcp", "http://10.0.0.5:8201/mcp"):
            with self.assertRaises(ConfigError):
                mcp_client(url, "local")
