"""The terminal interface: brand, splash, activity lines, slash commands. No network, no AWS, no real model."""

from __future__ import annotations

import io
import json
import math
import re
import unittest
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any
from unittest import mock

from strands import Agent
from strands.models import Model

from strands_orbits.groundstation import ground_station_tool
from strands_orbits.tui import brand, globe, session
from strands_orbits.tui.activity import Activity, clip, format_args, summarize
from strands_orbits.tui.console import Console, SessionInfo
from tests.test_groundstation import NOW, FakeGroundStation, make_tasker, sub_point_box, window

GREEN = "\x1b[38;2;0;204;95m"


class ScriptedModel(Model):
    """Calls one tool with fixed input, then says one sentence. Stands in for Bedrock."""

    def __init__(self, tool_name: str, tool_input: dict[str, Any], reply: str = "Here is what I found.") -> None:
        self.tool_name, self.tool_input, self.reply = tool_name, tool_input, reply

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> Any:
        return {}

    async def structured_output(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream(self, messages: Any, *args: Any, **kwargs: Any) -> AsyncGenerator[dict[str, Any], None]:
        last = messages[-1]
        done = any("toolResult" in block for block in last.get("content", []))
        yield {"messageStart": {"role": "assistant"}}
        if done:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": self.reply}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        else:
            yield {"contentBlockStart": {"start": {"toolUse": {"name": self.tool_name, "toolUseId": "t1"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(self.tool_input)}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        yield {
            "metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}, "metrics": {"latencyMs": 1}}
        }


def colored_console(buffer: io.StringIO | None = None) -> Console:
    out = buffer or io.StringIO()
    return Console(out, theme=brand.Theme(color=True, true=True), utf8=True, width=80)


def plain_console(buffer: io.StringIO | None = None, **kwargs: Any) -> Console:
    return Console(buffer or io.StringIO(), theme=brand.Theme(), utf8=False, width=80, **kwargs)


class BrandTest(unittest.TestCase):
    def test_the_tokens_are_the_strands_design_system_values(self) -> None:
        self.assertEqual(brand.GREEN, (0x00, 0xCC, 0x5F))
        self.assertEqual(brand.GREEN_BRIGHT, (0x00, 0xFF, 0x77))

    def test_color_follows_the_terminal_and_no_color(self) -> None:
        tty = mock.Mock(isatty=lambda: True)
        pipe = mock.Mock(isatty=lambda: False)
        self.assertTrue(brand.color_enabled(tty, {"TERM": "xterm"}))
        self.assertFalse(brand.color_enabled(pipe, {"TERM": "xterm"}))
        self.assertFalse(brand.color_enabled(tty, {"TERM": "xterm", "NO_COLOR": "1"}))
        self.assertFalse(brand.color_enabled(tty, {"TERM": "dumb"}))

    def test_a_theme_without_color_returns_text_unchanged(self) -> None:
        self.assertEqual(brand.Theme().green("hi"), "hi")
        self.assertEqual(brand.Theme(color=True).green("hi").count("hi"), 1)

    def test_there_is_no_second_accent_color(self) -> None:
        theme = brand.Theme(color=True, true=True)
        match = re.search(r"38;2;(\d+);(\d+);(\d+)m", theme.error("bad"))
        self.assertIsNotNone(match)
        red, green, blue = (int(g) for g in match.groups())  # type: ignore[union-attr]
        self.assertEqual((red, green, blue), (255, 255, 255))  # errors are bold white, never red


class GlobeTest(unittest.TestCase):
    def test_the_globe_has_one_satellite_in_brand_colors(self) -> None:
        art = "\n".join(globe.render(math.radians(35), brand.Theme(color=True, true=True)))
        self.assertEqual(art.count(globe.SATELLITE), 1)
        self.assertIn("38;2;0;255;119", art)
        self.assertIn("38;2;0;204;95", art)
        colors = set(re.findall(r"38;2;(\d+;\d+;\d+)m", art))
        self.assertEqual(colors, {"0;204;95", "0;255;119"})  # green and bright green, nothing else

    def test_it_fits_a_small_terminal(self) -> None:
        rows = globe.render(1.0)
        self.assertLessEqual(len(rows), 14)
        self.assertLessEqual(max(len(r) for r in rows), 32)

    def test_the_satellite_moves_and_hides_behind_the_globe(self) -> None:
        places = {tuple(globe.dots(math.radians(a))[2]) for a in range(0, 360, 20)}
        self.assertGreater(len(places), 10)
        hidden = [a for a in range(360) if not globe.dots(math.radians(a))[3]]
        self.assertTrue(hidden)  # part of the orbit is behind the globe

    def test_the_globe_itself_never_moves(self) -> None:
        self.assertEqual(globe.dots(0.2)[0], globe.dots(2.5)[0])


class SplashTest(unittest.TestCase):
    INFO = SessionInfo("9.9.9", "live Ground Station", ("Ohio 1", "Oregon 1"), "us-east-2", guard=True)

    def test_the_splash_names_the_product_and_what_this_session_can_do(self) -> None:
        console = colored_console()
        console.splash(self.INFO, animate=False)
        text = console.out.getvalue()
        for expected in (
            "STRANDS ORBITS",
            "v9.9.9",
            "live Ground Station",
            "Ohio 1, Oregon 1",
            "us-east-2",
            "Greenlight on",
        ):
            self.assertIn(expected, text)
        self.assertIn("The agent cannot approve it.", text)
        self.assertIn(globe.SATELLITE, text)
        self.assertIn(GREEN, text)

    def test_a_plain_terminal_gets_text_and_no_escape_codes(self) -> None:
        console = plain_console()
        console.splash(self.INFO, animate=False)
        text = console.out.getvalue()
        self.assertIn("STRANDS ORBITS", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn(globe.SATELLITE, text)

    def test_nothing_animates_when_output_is_not_a_terminal(self) -> None:
        console = colored_console()
        with mock.patch("strands_orbits.tui.console.time.sleep") as sleep:
            console.splash(self.INFO)  # animate left unset: StringIO is not a tty
        sleep.assert_not_called()

    def test_reduced_motion_is_respected(self) -> None:
        console = colored_console()
        console.out.isatty = lambda: True  # type: ignore[method-assign]
        with (
            mock.patch.dict("os.environ", {"ORBITS_NO_ANIMATION": "1"}),
            mock.patch("strands_orbits.tui.console.time.sleep") as sleep,
        ):
            console.splash(self.INFO)
        sleep.assert_not_called()

    def test_the_animation_ends_on_the_resting_frame(self) -> None:
        console = colored_console()
        with mock.patch("strands_orbits.tui.console.time.sleep"):
            console.splash(self.INFO, animate=True)
        rest = "\n".join(globe.render(math.radians(35), console.theme))
        self.assertIn(rest.splitlines()[2], console.out.getvalue().rsplit("STRANDS ORBITS", 1)[0][-4000:])

    def test_the_prompt_is_safe_for_readline(self) -> None:
        prompt = colored_console().prompt_text()
        self.assertIn("\x01\x1b[", prompt)
        self.assertIn("m\x02", prompt)


class SummaryTest(unittest.TestCase):
    def test_arguments_show_only_what_was_set(self) -> None:
        shown = format_args(
            {"action": "plan", "region_json": "[-84.9,38.4,-80.5,42.0]", "hours_ahead": 36.0, "candidate_id": ""}
        )
        self.assertEqual(shown, "action=plan region=[-84.9,38.4,-80.5,42.0] hours_ahead=36.0")

    def test_long_text_is_clipped(self) -> None:
        self.assertEqual(len(clip("x" * 500)), 110)

    def test_a_plan_says_how_many_passes_and_which_is_best(self) -> None:
        data = {
            "candidates": [
                {
                    "ground_station": "Ohio 1",
                    "start": "2026-12-20T07:37:00+00:00",
                    "max_elevation_deg": 77.0,
                    "estimated_region_coverage": 0.85,
                }
            ],
            "count": 1,
        }
        line = summarize({"action": "plan"}, data)
        self.assertIn("1 pass.", line)
        self.assertIn("Ohio 1", line)
        self.assertIn("85% coverage", line)

    def test_skipped_stations_are_named(self) -> None:
        data = {
            "candidates": [{"ground_station": "Ohio 1", "start": "2026-12-20T07:37:00+00:00"}],
            "stations_not_queried": {"Oregon 1": "X"},
        }
        self.assertIn("skipped: Oregon 1", summarize({"action": "plan"}, data))

    def test_each_outcome_reads_in_one_line(self) -> None:
        self.assertEqual(summarize({}, {"authorized": False}), "no approval for this window")
        self.assertIn("denied: no human approval", summarize({}, {"status": "denied", "reason": "no human approval"}))
        self.assertIn(
            "reserved abc",
            summarize(
                {},
                {
                    "status": "reserved",
                    "contact_id": "abc",
                    "start": "2026-12-20T07:37:00Z",
                    "end": "2026-12-20T07:46:00Z",
                },
            ),
        )
        self.assertEqual(summarize({}, {"status": "authorized"}), "approved on this terminal")
        self.assertEqual(summarize({}, "plain text"), "plain text")
        listed = summarize(
            {},
            {
                "status": "ok",
                "days": 14,
                "visuals": [
                    {
                        "n": 1,
                        "acquired_at": "2026-09-10T07:29:00Z",
                        "collection": "groundstation-viirs",
                        "id": "n20_I05",
                    },
                ],
            },
        )
        self.assertIn("Reply with a number", listed)
        self.assertIn("1. 2026-09-10 07:29  groundstation-viirs  n20_I05", listed)
        self.assertIn(
            "opened http://127.0.0.1:3101",
            summarize({}, {"status": "opened", "url": "http://127.0.0.1:3101/catalog?x=1"}),
        )


class ActivityTest(unittest.TestCase):
    """A scripted model drives the real Ground Station tool; the screen must show each step."""

    def make(self, tool_input: dict[str, Any], **console_kwargs: Any) -> tuple[Agent, Console, Any]:
        start = NOW + timedelta(hours=3)
        gs = FakeGroundStation([window(start)])
        tasker, _c, approver = make_tasker(gs)
        region = sub_point_box(tasker, start + timedelta(minutes=4)).as_list()
        tool = ground_station_tool(tasker)
        console = plain_console(**console_kwargs)
        agent = Agent(
            model=ScriptedModel("orbits_ground_station", {**tool_input, "region_json": json.dumps(region)}),
            tools=[tool],
            callback_handler=None,
        )
        session.attach(agent, console)
        return agent, console, approver

    def test_a_plan_shows_the_tool_its_arguments_its_result_and_the_answer(self) -> None:
        agent, console, _a = self.make({"action": "plan", "hours_ahead": 24})
        self.assertEqual(session.run_once(agent, console, "plan an Ohio pass"), 0)
        text = console.out.getvalue()
        self.assertIn("orbits_ground_station", text)
        self.assertIn("action=plan", text)
        self.assertIn("1 pass.", text)
        self.assertIn("Here is what I found.", text)
        self.assertLess(text.index("action=plan"), text.index("1 pass."))
        self.assertLess(text.index("1 pass."), text.index("Here is what I found."))

    def test_a_reservation_says_it_is_waiting_for_you(self) -> None:
        console = plain_console()
        event = mock.Mock(
            tool_use={"name": "orbits_ground_station", "input": {"action": "reserve", "candidate_id": "c1"}}
        )
        Activity(console).before(event)
        self.assertIn("Waiting for you.", console.out.getvalue())
        self.assertIn("Type the code", console.out.getvalue())

    def test_a_failed_tool_is_marked_and_does_not_hide_the_error(self) -> None:
        console = plain_console()
        activity = Activity(console)
        event = mock.Mock(
            tool_use={"name": "t", "input": {}}, exception=RuntimeError("AWS said no"), duration=0.3, result=None
        )
        activity.after(event)
        self.assertIn("x RuntimeError: AWS said no", console.out.getvalue())

    def test_verbose_shows_the_full_result(self) -> None:
        agent, console, _a = self.make({"action": "plan"}, verbose=True)
        session.run_once(agent, console, "plan")
        self.assertIn('"candidates"', console.out.getvalue())

    def test_the_activity_hook_cannot_change_what_the_agent_does(self) -> None:
        plain, _c, _a = self.make({"action": "plan"})
        session.run_once(plain, plain_console(), "plan")
        self.assertEqual(str(plain.messages[-1]["content"][0]["text"]), "Here is what I found.")


class CommandsTest(unittest.TestCase):
    def run_session(self, lines: list[str]) -> tuple[str, Agent]:
        console = plain_console()
        agent = Agent(model=ScriptedModel("none", {}), tools=[], callback_handler=None)
        session.attach(agent, console)
        info = SessionInfo("0.0.0", "simulation (no AWS, no reservations)")
        with mock.patch("builtins.input", side_effect=lines):
            code = session.run(agent, console, info, animate=False)
        self.assertEqual(code, 0)
        return console.out.getvalue(), agent

    def test_help_features_tools_and_quit(self) -> None:
        text, _a = self.run_session(["/help", "/features", "/tools", "/quit"])
        self.assertIn("/features", text)
        self.assertIn("ground_station", text)
        self.assertIn("strands-orbits setup", text)

    def test_ctrl_d_leaves(self) -> None:
        _t, _a = self.run_session([EOFError()])

    def test_ctrl_c_at_the_prompt_does_not_quit(self) -> None:
        text, _a = self.run_session([KeyboardInterrupt(), "/quit"])
        self.assertIn("Press Ctrl-D", text)

    def test_unknown_commands_are_refused_and_never_reach_the_model(self) -> None:
        text, agent = self.run_session(["/rm -rf", "/quit"])
        self.assertIn("Unknown command /rm", text)
        self.assertEqual(agent.messages, [])

    def test_verbose_toggles(self) -> None:
        text, _a = self.run_session(["/verbose", "/verbose", "/quit"])
        self.assertIn("Full tool results: on", text)
        self.assertIn("Full tool results: off", text)

    def test_new_starts_a_new_policy_session(self) -> None:
        console = plain_console()
        agent = Agent(model=ScriptedModel("none", {}), tools=[], callback_handler=None)
        calls: list[int] = []
        with mock.patch("builtins.input", side_effect=["/new", "/quit"]):
            session.run(agent, console, SessionInfo("0", "simulation"), new_task=lambda: calls.append(1), animate=False)
        self.assertEqual(calls, [1])

    def test_a_model_error_becomes_one_helpful_line(self) -> None:
        console = plain_console()
        agent = mock.Mock(side_effect=RuntimeError("Using the login credential provider requires botocore[crt]"))
        self.assertEqual(session.run_once(agent, console, "hi"), 1)
        self.assertIn("pip install 'botocore[crt]'", console.out.getvalue())
        self.assertNotIn("Traceback", console.out.getvalue())

    def test_friendly_errors(self) -> None:
        self.assertIn(
            "no usable AWS credentials", session.friendly_error(type("NoCredentialsError", (Exception,), {})("x"))
        )
        self.assertIn("ORBITS_MODEL_ID", session.friendly_error(RuntimeError("ResourceNotFoundException: model")))


if __name__ == "__main__":
    unittest.main()
