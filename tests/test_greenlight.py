"""The optional Greenlight guard: grants, the Gateway tools Lambda, the agent's client, fail-closed setup.

No network and no AWS. The Gateway is replaced by a function that calls the Lambda code directly.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from strands_orbits import cli, gateway_lambda
from strands_orbits.errors import ConfigError
from strands_orbits.gateway_client import (
    SESSION_HEADER,
    GatewayClient,
    GuardSettings,
    guarded_ground_station_tool,
    select_tool,
)
from strands_orbits.gateway_lambda import Refused, Tools, handler, tool_name
from strands_orbits.grants import (
    DynamoGrants,
    Grant,
    GrantError,
    MemoryGrants,
    grant_key,
    new_grant,
    parse_utc,
    utc_text,
)
from strands_orbits.groundstation import verify_downlink_only
from strands_orbits.purchasing import KEY as PURCHASING_KEY
from strands_orbits.readiness import proof_key
from tests.test_groundstation import (
    ACCOUNT,
    CONTACT_ID,
    GOOD_PROFILE,
    INSTANCE,
    NOW,
    PROFILE_ARN,
    ROLE_ARN,
    SAT_ARN,
    FakeEc2,
    FakeGroundStation,
    FakeS3,
    FakeScheduler,
    ScriptedApprover,
    config,
    make_tasker,
    sub_point_box,
    window,
)

START = NOW + timedelta(hours=3)
START_TEXT, END_TEXT = utc_text(START), utc_text(START + timedelta(minutes=9))
ARGS = {"ground_station": "Ohio 1", "start": START_TEXT, "end": END_TEXT}
LAMBDA_ENV = {
    "MISSION_PROFILE_ARN": PROFILE_ARN,
    "SATELLITE_ARN": SAT_ARN,
    "RECEIVER_INSTANCE_ID": INSTANCE,
    "SCHEDULER_ROLE_ARN": ROLE_ARN,
    "HEALTHCHECK_ROLE_ARN": ROLE_ARN,
    "CONTACT_RATE_USD_PER_MINUTE": "3",
}
FUNCTION_ARN = f"arn:aws:lambda:us-east-2:{ACCOUNT}:function:tools"


def prove_receiver(store: MemoryGrants, instance: str = INSTANCE) -> None:
    store.put(Grant(proof_key(instance), "alex", int(NOW.timestamp()) + 3600, "toggle-test-passed"))


def turn_purchasing_on(store: MemoryGrants) -> None:
    store.put(Grant(PURCHASING_KEY, "alex", int(NOW.timestamp()) + 3600, "purchasing-switch"))


URL = "https://abc123.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp"


def key() -> str:
    return grant_key("Ohio 1", START_TEXT, END_TEXT, PROFILE_ARN, 43013)


def approved(store: MemoryGrants, who: str = "alex") -> None:
    store.put(new_grant(key(), who, "d" * 32, ttl_seconds=600, clock=lambda: NOW.timestamp()))


def make_tools(
    store: MemoryGrants,
    gs: FakeGroundStation | None = None,
    scheduler: FakeScheduler | None = None,
    proven: bool = True,
    buying: bool = True,
    **env: str,
) -> tuple[Tools, FakeGroundStation, FakeScheduler]:
    gs = gs or FakeGroundStation()
    scheduler = scheduler or FakeScheduler()
    with mock.patch.dict("os.environ", {**LAMBDA_ENV, **env}):
        tools = Tools(store, gs, scheduler, FakeEc2(), s3=FakeS3(), now=lambda: NOW)
    tools.function_arn = FUNCTION_ARN
    if proven:
        prove_receiver(store)
    if buying:
        turn_purchasing_on(store)
    return tools, gs, scheduler


class PurchasingSwitchTest(unittest.TestCase):
    def test_switch_off_blocks_authorization_and_reservation(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, scheduler = make_tools(store, buying=False)
        result = tools.check_authorization(ARGS)
        self.assertFalse(result["authorized"])
        self.assertFalse(result["purchasing_enabled"])
        self.assertEqual(result["price_usd"], 27.0)
        with self.assertRaises(Refused) as caught:
            tools.reserve_contact(ARGS)
        self.assertIn("purchasing is off", str(caught.exception))
        self.assertEqual((gs.reserved, scheduler.created), ([], []))

    def test_an_unset_rate_means_no_price_and_no_purchase(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store, CONTACT_RATE_USD_PER_MINUTE="0")
        self.assertFalse(tools.check_authorization(ARGS)["authorized"])
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.reserved, [])

    def test_a_rate_above_the_limit_stops_every_tool(self) -> None:
        with self.assertRaises(Refused) as caught:
            make_tools(MemoryGrants(), CONTACT_RATE_USD_PER_MINUTE="12.5")
        self.assertIn("above the limit", str(caught.exception))

    def test_the_price_is_in_the_answers(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, _gs, _s = make_tools(store)
        self.assertEqual(tools.check_authorization(ARGS)["price_usd"], 27.0)
        self.assertEqual(tools.reserve_contact(ARGS)["price_usd"], 27.0)


class ReceiverReadinessTest(unittest.TestCase):
    def test_no_proof_blocks_authorization_and_reservation(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, scheduler = make_tools(store, proven=False)
        result = tools.check_authorization(ARGS)
        self.assertFalse(result["authorized"])
        self.assertFalse(result["receiver_ready"])
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual((gs.reserved, scheduler.created), ([], []))

    def test_an_expired_proof_blocks_reservation(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store, proven=False)
        store.put(Grant(proof_key(INSTANCE), "alex", int(NOW.timestamp()) - 1, "toggle-test-passed"))
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.reserved, [])

    def test_a_contact_without_enough_notice_is_refused(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store, MIN_NOTICE_MINUTES="400")
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.reserved, [])

    def test_the_health_check_cancels_the_contact_when_the_receiver_is_down(self) -> None:
        store = MemoryGrants()
        tools, gs, scheduler = make_tools(store)
        tools.ssm = None
        tools.ec2 = FakeEc2()  # reports the receiver as stopped
        gs.tags = {"orbits-request": "x"}
        result = tools.verify_receiver({"contact_id": CONTACT_ID})
        self.assertEqual(result["status"], "cancelled_receiver_unhealthy")
        self.assertEqual(gs.cancelled, [CONTACT_ID])

    def test_the_scheduler_event_reaches_verify_receiver_only_with_the_action(self) -> None:
        tools, _gs, _s = make_tools(MemoryGrants())
        self.assertEqual(handler({"contact_id": CONTACT_ID}, object(), tools=tools)["status"], "denied")


class DestinationGateTest(unittest.TestCase):
    def test_no_destination_refuses_reservation_and_authorization(self) -> None:
        store = MemoryGrants()
        approved(store)
        ec2_only = dict(
            GOOD_PROFILE, dataflowEdges=[[config("antenna-downlink-demod-decode"), config("dataflow-endpoint")]]
        )
        tools, gs, _s = make_tools(store, gs=FakeGroundStation(profile=ec2_only))
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.reserved, [])
        result = tools.check_authorization(ARGS)
        self.assertFalse(result["authorized"])
        self.assertFalse(result["destination_confirmed"])


class GrantTest(unittest.TestCase):
    def test_the_key_changes_with_any_part_of_the_window(self) -> None:
        base = key()
        self.assertEqual(base, key())
        self.assertNotEqual(base, grant_key("Ohio 2", START_TEXT, END_TEXT, PROFILE_ARN, 43013))
        self.assertNotEqual(
            base, grant_key("Ohio 1", START_TEXT, utc_text(START + timedelta(minutes=10)), PROFILE_ARN, 43013)
        )
        self.assertNotEqual(base, grant_key("Ohio 1", START_TEXT, END_TEXT, PROFILE_ARN, 25544))

    def test_times_must_be_canonical(self) -> None:
        for bad in ("2026-12-20 07:37:00", "2026-12-20T07:37:00+00:00", "tomorrow", ""):
            with self.assertRaises(GrantError):
                parse_utc(bad)

    def test_a_grant_can_be_used_once_and_released(self) -> None:
        store = MemoryGrants()
        approved(store)
        store.consume(key(), NOW.timestamp())
        with self.assertRaises(GrantError):
            store.consume(key(), NOW.timestamp())
        store.release(key())
        store.consume(key(), NOW.timestamp())

    def test_an_expired_grant_is_refused(self) -> None:
        store = MemoryGrants()
        approved(store)
        with self.assertRaises(GrantError):
            store.consume(key(), NOW.timestamp() + 601)

    def test_a_grant_lasts_between_30_seconds_and_an_hour(self) -> None:
        for ttl in (5, 7200):
            with self.assertRaises(GrantError):
                new_grant("k", "me", "d", ttl_seconds=ttl)


class FakeDynamo:
    class ConditionalCheckFailedException(Exception):
        pass

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def put_item(self, TableName: str, Item: dict[str, Any]) -> None:
        self.items[Item["grant_id"]["S"]] = Item

    def get_item(self, TableName: str, Key: dict[str, Any], ConsistentRead: bool) -> dict[str, Any]:
        item = self.items.get(Key["grant_id"]["S"])
        return {"Item": item} if item else {}

    def update_item(self, **kw: Any) -> dict[str, Any]:
        item = self.items.get(kw["Key"]["grant_id"]["S"])
        values = kw["ExpressionAttributeValues"]
        if item is None:
            raise self.ConditionalCheckFailedException()
        if ":now" in values:
            if item["used"]["BOOL"] or int(item["expires_at"]["N"]) <= int(values[":now"]["N"]):
                raise self.ConditionalCheckFailedException()
            old = json.loads(json.dumps(item))
            item["used"] = {"BOOL": True}
            return {"Attributes": old}
        item["used"] = values[":f"]
        return {}


class DynamoGrantsTest(unittest.TestCase):
    def test_put_get_consume_once_release(self) -> None:
        store = DynamoGrants("t", client=FakeDynamo())
        grant = new_grant(key(), "alex", "d" * 32, ttl_seconds=600, clock=lambda: NOW.timestamp())
        store.put(grant)
        self.assertEqual(store.get(key()), grant)
        self.assertIsNone(store.get("missing"))
        self.assertEqual(store.consume(key(), NOW.timestamp()).approved_by, "alex")
        with self.assertRaises(GrantError):
            store.consume(key(), NOW.timestamp())
        store.release(key())
        store.consume(key(), NOW.timestamp())


class LambdaToolsTest(unittest.TestCase):
    def test_check_authorization_follows_the_grant(self) -> None:
        store = MemoryGrants()
        tools, _gs, _s = make_tools(store)
        self.assertFalse(tools.check_authorization(ARGS)["authorized"])
        approved(store)
        result = tools.check_authorization(ARGS)
        self.assertTrue(result["authorized"])
        self.assertEqual(result["approved_by"], "alex")

    def test_reserve_without_a_grant_books_nothing(self) -> None:
        tools, gs, scheduler = make_tools(MemoryGrants())
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.reserved, [])
        self.assertEqual(scheduler.created, [])

    def test_reserve_with_a_grant_books_once_with_the_approval_tags(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, scheduler = make_tools(store)
        result = tools.reserve_contact(ARGS)
        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["contact_id"], CONTACT_ID)
        (booked,) = gs.reserved
        self.assertEqual(booked["missionProfileArn"], PROFILE_ARN)
        self.assertEqual(booked["satelliteArn"], SAT_ARN)
        self.assertEqual(booked["tags"]["orbits-approved-by"], "alex")
        self.assertEqual(len(scheduler.created), 3)  # receiver start, receiver stop, pre-contact health check
        with self.assertRaises(Refused):  # the grant is used up
            tools.reserve_contact(ARGS)
        self.assertEqual(len(gs.reserved), 1)

    def test_a_grant_for_one_window_does_not_book_another(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store)
        other = {**ARGS, "end": utc_text(START + timedelta(minutes=8))}
        with self.assertRaises(Refused):
            tools.reserve_contact(other)
        self.assertEqual(gs.reserved, [])

    def test_the_agent_cannot_pick_another_station_length_or_time(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store)
        long = {**ARGS, "end": utc_text(START + timedelta(minutes=30))}
        soon = {**ARGS, "start": utc_text(NOW + timedelta(minutes=1)), "end": utc_text(NOW + timedelta(minutes=5))}
        for bad in ({**ARGS, "ground_station": "Hawaii 1"}, long, soon, {**ARGS, "start": "tomorrow"}, {}):
            with self.assertRaises(Refused):
                tools.reserve_contact(bad)
        self.assertEqual(gs.reserved, [])

    def test_an_uplink_profile_is_refused_and_the_grant_is_kept(self) -> None:
        store = MemoryGrants()
        approved(store)
        bad = dict(GOOD_PROFILE, dataflowEdges=[[config("uplink-echo"), config("dataflow-endpoint")]])
        tools, gs, _s = make_tools(store, FakeGroundStation(profile=bad))
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertFalse(store.get(key()).used)  # type: ignore[union-attr]
        self.assertEqual(gs.reserved, [])

    def test_a_failed_booking_gives_the_grant_back(self) -> None:
        store = MemoryGrants()
        approved(store)
        gs = FakeGroundStation()
        gs.reserve_contact = mock.Mock(side_effect=RuntimeError("aws down"))  # type: ignore[method-assign]
        tools, _g, _s = make_tools(store, gs)
        with self.assertRaises(RuntimeError):
            tools.reserve_contact(ARGS)
        self.assertFalse(store.get(key()).used)  # type: ignore[union-attr]

    def test_a_broken_receiver_setup_cancels_the_contact(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store, scheduler=FakeScheduler(fail=True))
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.cancelled, [CONTACT_ID])

    def test_too_many_pending_contacts_stops_a_reservation(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store, FakeGroundStation(pending=3))
        with self.assertRaises(Refused):
            tools.reserve_contact(ARGS)
        self.assertEqual(gs.reserved, [])

    def test_cancel_only_touches_contacts_this_system_booked(self) -> None:
        store = MemoryGrants()
        approved(store)
        tools, gs, _s = make_tools(store)
        with self.assertRaises(Refused):
            tools.cancel_contact({"contact_id": CONTACT_ID})  # no orbits tag yet
        tools.reserve_contact(ARGS)
        self.assertEqual(tools.cancel_contact({"contact_id": CONTACT_ID})["status"], "cancelled")
        with self.assertRaises(Refused):
            tools.cancel_contact({"contact_id": "../x"})

    def test_a_satellite_that_is_not_allowed_stops_startup(self) -> None:
        with self.assertRaises(Refused):
            make_tools(MemoryGrants(), NORAD_ID="25544")

    def test_missing_configuration_stops_startup(self) -> None:
        with mock.patch.dict("os.environ", {"MISSION_PROFILE_ARN": ""}), self.assertRaises(Refused):
            Tools(MemoryGrants(), FakeGroundStation())


class HandlerTest(unittest.TestCase):
    def ctx(self, name: str) -> Any:
        return mock.Mock(client_context=mock.Mock(custom={"bedrockAgentCoreToolName": f"contacts___{name}"}))

    def test_tool_name_comes_from_the_client_context(self) -> None:
        self.assertEqual(tool_name(self.ctx("reserve_contact")), "reserve_contact")
        self.assertEqual(tool_name(mock.Mock(client_context=None)), "")

    def test_an_unknown_tool_is_denied(self) -> None:
        tools, _g, _s = make_tools(MemoryGrants())
        self.assertEqual(handler({}, self.ctx("delete_everything"), tools=tools)["status"], "denied")
        self.assertEqual(handler({}, mock.Mock(client_context=None), tools=tools)["status"], "denied")

    def test_a_refusal_is_returned_not_raised(self) -> None:
        tools, gs, _s = make_tools(MemoryGrants())
        result = handler(ARGS, self.ctx("reserve_contact"), tools=tools)
        self.assertEqual(result["status"], "denied")
        self.assertEqual(gs.reserved, [])

    def test_a_refused_authorization_check_still_returns_authorized_false(self) -> None:
        tools, _gs, _s = make_tools(MemoryGrants())
        result = handler({"ground_station": "bad"}, self.ctx("check_authorization"), tools=tools)
        self.assertEqual(result["status"], "denied")
        self.assertFalse(result["authorized"])

    def test_the_downlink_rule_matches_the_local_tool(self) -> None:
        profiles = [
            GOOD_PROFILE,
            {},
            {"dataflowEdges": [["not-an-arn"]]},
            dict(GOOD_PROFILE, dataflowEdges=[[config("uplink-echo")]]),
            dict(GOOD_PROFILE, dataflowEdges=[[config("tracking")]]),
            dict(GOOD_PROFILE, dataflowEdges=[[config("dataflow-endpoint")]]),
        ]
        for profile in profiles:
            local = remote = None
            try:
                verify_downlink_only(profile)
            except Exception as exc:
                local = type(exc).__name__
            try:
                gateway_lambda.verify_downlink_only(profile)
            except Refused:
                remote = "refused"
            self.assertEqual(local is None, remote is None, profile)


class LambdaPackageTest(unittest.TestCase):
    def test_the_zip_runs_without_the_rest_of_the_package(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "tools.zip"
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(cli.main(["greenlight", "package", "--out", str(target)]), 0)
            with zipfile.ZipFile(target) as bundle:
                self.assertEqual(
                    sorted(bundle.namelist()),
                    ["destination.py", "gateway_lambda.py", "grants.py", "purchasing.py", "readiness.py"],
                )
                bundle.extractall(folder)
            code = (
                f"import sys; sys.path.insert(0, {folder!r}); import gateway_lambda; "
                "assert 'strands' not in sys.modules and 'strands_orbits' not in sys.modules"
            )
            run = subprocess.run(  # noqa: S603
                [sys.executable, "-I", "-c", code],
                cwd=folder,
                capture_output=True,
                text=True,
                env={"PYTHONPATH": folder},
            )
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_it_will_not_overwrite_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "tools.zip"
            target.write_text("keep")
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                self.assertEqual(cli.main(["greenlight", "package", "--out", str(target)]), 2)
            self.assertEqual(target.read_text(), "keep")


class TemplateAndSchemaTest(unittest.TestCase):
    def test_the_template_is_lint_clean_and_keeps_the_roles_apart(self) -> None:
        from tests.test_templates import _lint, _resources

        _lint("greenlight-gateway.yaml")
        resources = _resources("greenlight-gateway.yaml")

        def statements(name: str) -> dict[str, Any]:
            raw = resources[name]["Properties"]
            doc = raw["PolicyDocument"] if "PolicyDocument" in raw else raw["Policies"][0]["PolicyDocument"]
            return {s["Sid"]: s for s in doc["Statement"] if isinstance(s, dict) and "Sid" in s}

        tool = statements("ToolRole")
        self.assertEqual(
            sorted(tool["UseGrantsButNeverCreateThem"]["Action"]), ["dynamodb:GetItem", "dynamodb:UpdateItem"]
        )
        reserve = tool["ReserveOnlyApprovedTaggedContacts"]
        self.assertEqual(reserve["Condition"]["Null"]["aws:RequestTag/orbits-approved-by"], "false")
        self.assertEqual(statements("ApproverPolicy")["WriteGrants"]["Action"], "dynamodb:PutItem")
        deny = statements("AgentPolicy")["NeverReserveCancelOrWriteGrants"]
        self.assertEqual(deny["Effect"], "Deny")
        self.assertIn("groundstation:ReserveContact", deny["Action"])
        self.assertIn("dynamodb:PutItem", deny["Action"])
        every_allow = [
            action
            for name in ("AgentPolicy", "ApproverPolicy")
            for s in statements(name).values()
            if s["Effect"] == "Allow"
            for action in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        ]
        self.assertNotIn("groundstation:ReserveContact", every_allow)
        self.assertNotIn("uplink", json.dumps(resources).lower())

    def test_every_variable_the_lambda_reads_is_set_by_the_template(self) -> None:
        from tests.test_templates import _resources

        env = _resources("greenlight-gateway.yaml")["ToolFunction"]["Properties"]["Environment"]["Variables"]
        source = (Path(gateway_lambda.__file__)).read_text()
        import re

        read = set(re.findall(r'_env\("([A-Z_]+)"', source))
        self.assertEqual(
            read
            - set(env)
            - {
                "AWS_REGION",
                "AWS_DEFAULT_REGION",
                "RECEIVER_LEAD_MINUTES",
                "RECEIVER_STOP_MINUTES",
                "MIN_NOTICE_MINUTES",
                "HEALTH_CHECK_LEAD_MINUTES",
            },
            set(),
        )

    def test_the_schema_names_exactly_the_tools_the_lambda_serves(self) -> None:
        self.assertEqual([t["name"] for t in gateway_lambda.TOOL_SCHEMA], list(gateway_lambda._TOOLS))
        for entry in gateway_lambda.TOOL_SCHEMA:
            self.assertTrue(entry["description"])
            self.assertEqual(entry["inputSchema"]["type"], "object")
            self.assertEqual(entry["outputSchema"]["type"], "object")
        check = gateway_lambda.TOOL_SCHEMA[0]["outputSchema"]
        self.assertEqual(check["properties"]["authorized"]["type"], "boolean")

    def test_target_config_prints_valid_json_and_checks_the_arn(self) -> None:
        arn = "arn:aws:lambda:us-east-2:111122223333:function:orbits-tools"
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.assertEqual(cli.main(["greenlight", "target-config", "--lambda-arn", arn]), 0)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["mcp"]["lambda"]["lambdaArn"], arn)
        self.assertEqual(len(parsed["mcp"]["lambda"]["toolSchema"]["inlinePayload"]), 3)
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(cli.main(["greenlight", "target-config", "--lambda-arn", "nope"]), 2)


class FakeGateway:
    """Stands in for the Gateway: records headers and runs the Lambda tools."""

    def __init__(self, tools: Tools, deny: str = "") -> None:
        self.tools, self.deny, self.headers, self.bodies = tools, deny, [], []

    def __call__(self, url: str, body: bytes, headers: Any) -> bytes:
        self.headers.append(dict(headers))
        self.bodies.append(json.loads(body))
        if self.deny:
            return json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32002, "message": self.deny}}).encode()
        params = self.bodies[-1]["params"]
        context = mock.Mock(client_context=mock.Mock(custom={"bedrockAgentCoreToolName": params["name"]}))
        result = handler(params["arguments"], context, tools=self.tools)
        return json.dumps(
            {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(result)}]}}
        ).encode()


def client(transport: Any) -> GatewayClient:
    return GatewayClient(URL, "us-east-2", transport=transport, signer=lambda url, body, region: {"x-signed": "yes"})


class GatewayClientTest(unittest.TestCase):
    def test_only_gateway_urls_are_accepted(self) -> None:
        for bad in (
            "http://abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp",
            "https://evil.example.com/mcp",
            "",
        ):
            with self.assertRaises(ConfigError):
                GatewayClient(bad, "us-east-2")

    def test_every_call_carries_the_session_id_and_a_new_task_gets_a_new_one(self) -> None:
        gateway = FakeGateway(make_tools(MemoryGrants())[0])
        c = client(gateway)
        c.call("check_authorization", ARGS)
        first = gateway.headers[-1][SESSION_HEADER]
        self.assertEqual(gateway.headers[-1]["x-signed"], "yes")
        self.assertEqual(gateway.bodies[-1]["params"]["name"], "contacts___check_authorization")
        c.new_session()
        c.call("check_authorization", ARGS)
        self.assertNotEqual(first, gateway.headers[-1][SESSION_HEADER])

    def test_a_policy_denial_becomes_a_denied_result(self) -> None:
        out = client(FakeGateway(make_tools(MemoryGrants())[0], deny="blocked by policy")).call("reserve_contact", ARGS)
        self.assertEqual(out["status"], "denied_by_gateway")
        self.assertIn("blocked", out["detail"])

    def test_garbage_is_not_trusted(self) -> None:
        self.assertEqual(
            client(lambda u, b, h: b'{"result": {"isError": true, "content": [{"type": "text", "text": "x"}]}}').call(
                "t", {}
            )["status"],
            "denied_by_gateway",
        )
        self.assertEqual(
            client(lambda u, b, h: b'{"result": {"content": [{"type": "text", "text": "not json"}]}}').call("t", {})[
                "status"
            ],
            "denied_by_gateway",
        )


class GuardSetupTest(unittest.TestCase):
    def test_off_means_no_guard(self) -> None:
        self.assertIsNone(GuardSettings.from_env({}))
        self.assertIsNone(GuardSettings.from_env({"ORBITS_GREENLIGHT": "false"}))

    def test_on_but_half_set_up_fails_closed(self) -> None:
        for env in ({"ORBITS_GREENLIGHT": "true"}, {"ORBITS_GREENLIGHT": "true", "ORBITS_GATEWAY_URL": URL}):
            with self.assertRaises(ConfigError):
                GuardSettings.from_env(env)

    def test_select_tool_never_falls_back_to_a_direct_reserve(self) -> None:
        tasker, _c, _a = make_tasker(FakeGroundStation())
        with self.assertRaises(ConfigError):
            select_tool(tasker, {"ORBITS_GREENLIGHT": "true"})
        direct, gateway = select_tool(tasker, {})
        self.assertIsNone(gateway)
        self.assertIn("reserve", direct.tool_spec["description"])

    def test_the_guarded_tool_has_no_direct_reserve_and_no_way_to_approve(self) -> None:
        tasker, _c, _a = make_tasker(FakeGroundStation())
        tool = guarded_ground_station_tool(tasker, client(lambda u, b, h: b"{}"), MemoryGrants())
        properties = tool.tool_spec["inputSchema"]["json"]["properties"]
        self.assertFalse([name for name in properties if "approv" in name.lower() or "token" in name.lower()])


class EndToEndTest(unittest.TestCase):
    """plan -> authorize (person) -> check -> reserve through the Gateway -> booked, then refused a second time."""

    def setUp(self) -> None:
        self.gs = FakeGroundStation([window(START)])
        self.store = MemoryGrants()
        self.approver = ScriptedApprover()
        self.tasker, _c, _a = make_tasker(self.gs, approver=self.approver)
        tools, _g, _s = make_tools(self.store, self.gs)
        self.gateway = FakeGateway(tools)
        self.tool = guarded_ground_station_tool(self.tasker, client(self.gateway), self.store)
        region = json.dumps(sub_point_box(self.tasker, START + timedelta(minutes=4)).as_list())
        self.cid = self.tool(action="plan", region_json=region, hours_ahead=24)["candidates"][0]["candidate_id"]

    def test_reserving_before_authorizing_is_denied(self) -> None:
        self.assertEqual(self.tool(action="check", candidate_id=self.cid)["authorized"], False)
        self.assertEqual(self.tool(action="reserve", candidate_id=self.cid)["status"], "denied")
        self.assertEqual(self.gs.reserved, [])

    def test_a_person_who_says_no_creates_no_grant(self) -> None:
        self.approver.decision = None
        self.assertEqual(self.tool(action="authorize", candidate_id=self.cid)["status"], "denied")
        grants = [k for k in self.store.items if not k.startswith("receiver-ready-") and k != PURCHASING_KEY]
        self.assertEqual(grants, [])
        self.assertEqual(self.tool(action="reserve", candidate_id=self.cid)["status"], "denied")
        self.assertEqual(self.gs.reserved, [])

    def test_the_approved_window_is_booked_once(self) -> None:
        self.assertEqual(self.tool(action="authorize", candidate_id=self.cid)["status"], "authorized")
        self.assertTrue(self.tool(action="check", candidate_id=self.cid)["authorized"])
        booked = self.tool(action="reserve", candidate_id=self.cid)
        self.assertEqual(booked["status"], "reserved")
        self.assertEqual(booked["approved_by"], "alex")
        self.assertEqual(self.tool(action="reserve", candidate_id=self.cid)["status"], "denied")
        self.assertEqual(len(self.gs.reserved), 1)
        self.assertEqual(len(self.approver.calls), 1)

    def test_a_gateway_policy_denial_stops_the_reservation(self) -> None:
        self.tool(action="authorize", candidate_id=self.cid)
        self.gateway.deny = "no check_authorization earlier in this session"
        out = self.tool(action="reserve", candidate_id=self.cid)
        self.assertEqual(out["status"], "denied_by_gateway")
        self.assertEqual(self.gs.reserved, [])

    def test_unknown_actions_are_refused(self) -> None:
        for action in ("send_command", "approve"):
            with self.assertRaises(ValueError):
                self.tool(action=action)


if __name__ == "__main__":
    unittest.main()
