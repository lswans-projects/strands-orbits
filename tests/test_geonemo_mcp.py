"""GeoNeMo MCP: every server tool, skill resources, and saved pictures. No network."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from strands_orbits.geonemo_client import GeoNemoClient, GeoNemoError
from strands_orbits.geonemo_mcp import media_tool, skill_tool


class Resource:
    def __init__(self, name: str, uri: str) -> None:
        self.name, self.uri = name, uri


class Page:
    def __init__(self, resources: list[Resource], nextCursor: str | None = None) -> None:
        self.resources, self.nextCursor = resources, nextCursor


class Read:
    def __init__(self, text: str) -> None:
        self.contents = [type("Bit", (), {"text": text})()]


class FakeMcp:
    def __init__(self) -> None:
        self.reads: list[str] = []

    def list_resources_sync(self, pagination_token: str | None = None) -> Page:
        if pagination_token is None:
            return Page([Resource("one", "skill://one")], "more")
        return Page([Resource("two", "skill://two")])

    def read_resource_sync(self, uri: str) -> Read:
        self.reads.append(uri)
        return Read("do the thing")


class SkillTest(unittest.TestCase):
    def test_list_walks_every_page_and_read_returns_the_text(self) -> None:
        fake = FakeMcp()
        tool = skill_tool(fake)
        listed = tool(action="list")
        self.assertEqual([item["uri"] for item in listed["resources"]], ["skill://one", "skill://two"])
        self.assertEqual(
            tool(action="read", uri="skill://one"), {"status": "ok", "uri": "skill://one", "text": "do the thing"}
        )
        self.assertEqual(fake.reads, ["skill://one"])
        self.assertEqual(tool(action="read")["status"], "denied")
        self.assertEqual(tool(action="nope")["status"], "denied")

    def test_a_stopped_server_is_unavailable_not_a_crash(self) -> None:
        class Down:
            def list_resources_sync(self, pagination_token: str | None = None) -> Page:
                raise RuntimeError("not started")

        self.assertEqual(skill_tool(Down())(action="list")["status"], "unavailable")

    def test_a_huge_skill_is_refused(self) -> None:
        class Big(FakeMcp):
            def read_resource_sync(self, uri: str) -> Read:
                return Read("x" * 100_001)

        self.assertEqual(skill_tool(Big())(action="read", uri="skill://one")["status"], "denied")


class MediaToolTest(unittest.TestCase):
    def test_preview_saves_a_file_and_a_bad_action_does_not(self) -> None:
        client = mock.Mock()
        client.preview.return_value = {"media_type": "image/jpeg", "content": b"\xff\xd8hi"}
        tool = media_tool(client)
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", {"ORBITS_STATE_DIR": folder}):
            saved = tool(action="preview", collection="groundstation-viirs", record_id="n20_I05")
            self.assertEqual(Path(saved["path"]).read_bytes(), b"\xff\xd8hi")
            self.assertTrue(saved["path"].endswith("groundstation-viirs-n20_I05-preview.jpg"))
        self.assertEqual(tool(action="draw", collection="c", record_id="r")["status"], "denied")
        client.preview.assert_called_once()


class VisualsTest(unittest.TestCase):
    def test_the_list_is_numbered_and_open_waits_for_a_live_console(self) -> None:
        from strands_orbits.geonemo_mcp import open_tool, visuals_tool

        client = mock.Mock()
        client.recent_visuals.return_value = [
            {
                "collection": "groundstation-viirs",
                "id": "n20_20260910_0729_I05",
                "text": "pass",
                "acquired_at": "2026-09-10T07:29:00Z",
            }
        ]
        listed = visuals_tool(client)(days=14)
        self.assertEqual(listed["visuals"][0]["n"], 1)
        opened: list[str] = []
        tool = open_tool(client, opener=lambda url: opened.append(url) or True)
        with mock.patch("strands_orbits.geonemo_mcp.console_reachable", return_value=False):
            denied = tool(collection="groundstation-viirs", record_id="n20_20260910_0729_I05")
        self.assertEqual(denied["status"], "denied")
        self.assertEqual(opened, [])
        with mock.patch("strands_orbits.geonemo_mcp.console_reachable", return_value=True):
            result = tool(collection="groundstation-viirs", record_id="n20_20260910_0729_I05")
        self.assertEqual(result["status"], "opened")
        self.assertEqual(opened, [result["url"]])
        self.assertIn("collection=groundstation-viirs", result["url"])
        self.assertIn("source_id=n20_20260910_0729_I05", result["url"])
        self.assertTrue(result["url"].startswith("http://127.0.0.1:3101/catalog?"))

    def test_the_chat_gets_the_list_and_open_tools_without_live_tasking(self) -> None:
        from strands_orbits.geonemo_mcp import chat_tools

        tools = chat_tools({"ORBITS_GEONEMO_URL": "http://127.0.0.1:8101"})
        self.assertEqual(sorted(tool.tool_name for tool in tools), ["geonemo_media", "geonemo_open", "geonemo_visuals"])
        self.assertEqual(chat_tools({}), [])


class SettingsTest(unittest.TestCase):
    def test_the_mcp_url_is_saved_and_must_be_loopback(self) -> None:
        from strands_orbits import awssetup

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "aws.toml"
            awssetup.save_settings(awssetup.AwsSettings(geonemo_mcp_url="http://127.0.0.1:8201/mcp"), path)
            self.assertEqual(awssetup.load_settings(path).geonemo_mcp_url, "http://127.0.0.1:8201/mcp")
        problems = " ".join(
            awssetup.validate(
                awssetup.AwsSettings(
                    profile="p",
                    region="us-east-2",
                    mission_profile_arn="arn:aws:groundstation:us-east-2:111122223333:mission-profile/"
                    "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
                    geonemo_mcp_url="https://geonemo.example/mcp",
                )
            )
        )
        self.assertIn("MCP URL must be loopback", problems)
        env = {"ORBITS_GS_GEONEMO_MCP_URL": "http://localhost:8201/mcp"}
        self.assertEqual(
            awssetup.from_environment(env, awssetup.AwsSettings()).geonemo_mcp_url, env["ORBITS_GS_GEONEMO_MCP_URL"]
        )


class ClientGuardTest(unittest.TestCase):
    def test_a_picture_call_rejects_a_size_before_any_request(self) -> None:
        client = GeoNemoClient("http://127.0.0.1:8101")
        with self.assertRaises(GeoNemoError):
            client.preview("c", "r", max_width=1)
        with self.assertRaises(GeoNemoError):
            client.georeferenced_window("c", "r", x=0, y=0, width=0, height=10)
