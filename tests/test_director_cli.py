"""Launch director loading and the strands-orbits command. No network, no AWS."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from strands.models import Model

from strands_orbits import cli
from strands_orbits.director import (
    TEMPLATE,
    DirectorContext,
    DirectorError,
    compose_agent,
    load_director,
)
from strands_orbits.groundstation import ground_station_tool
from tests.test_groundstation import NOW, FakeGroundStation, make_tasker, settings, sub_point_box, window


class StubModel(Model):
    """A model that is never called."""

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> Any:
        return {}

    def structured_output(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    def stream(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


def context() -> DirectorContext:
    tasker, _c, _a = make_tasker(FakeGroundStation())
    return DirectorContext(settings(), tasker, ground_station_tool(tasker), None, StubModel())


def write(directory: str, name: str, text: str) -> Path:
    path = Path(directory) / name
    path.write_text(text, encoding="utf-8")
    return path


class LoadDirectorTest(unittest.TestCase):
    def test_refuses_files_that_are_not_plain_python_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertRaises(DirectorError, load_director, write(folder, "agent.txt", "x = 1"))
            self.assertRaises(DirectorError, load_director, Path(folder))
            real = write(folder, "real.py", "x = 1")
            link = Path(folder) / "link.py"
            link.symlink_to(real)
            self.assertRaises(DirectorError, load_director, link)
            self.assertRaises(DirectorError, load_director, write(folder, "big.py", "# " + "x" * 300_000))
            with self.assertRaisesRegex(DirectorError, "failed to load"):
                load_director(write(folder, "broken.py", "raise RuntimeError('boom')"))
            self.assertEqual(load_director(real).x, 1)  # type: ignore[attr-defined]

    def test_the_template_loads_and_adds_no_extra_tools(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            module = load_director(write(folder, "agent.py", TEMPLATE))
        agent = compose_agent(module, context())
        self.assertEqual(sorted(agent.tool_names), ["orbits_ground_station"])
        self.assertIn("Director instructions", agent.system_prompt)
        self.assertIn("There is no way to command a satellite", agent.system_prompt)
        self.assertIn("use the GeoNeMo tools", agent.system_prompt)

    def test_a_plain_director_adds_a_prompt_and_tools_without_dropping_the_safety_text(self) -> None:
        source = (
            "from strands import tool\n"
            "@tool\n"
            "def ping() -> str:\n"
            "    '''Say pong.'''\n"
            "    return 'pong'\n"
            "TOOLS = [ping]\n"
            "SYSTEM_PROMPT_EXTRA = 'Be brief.'\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            agent = compose_agent(load_director(write(folder, "agent.py", source)), context())
        self.assertEqual(sorted(agent.tool_names), ["orbits_ground_station", "ping"])
        self.assertIn("Be brief.", agent.system_prompt)
        self.assertIn("Never reserve unless the user asked", agent.system_prompt)

    def test_no_director_gives_the_default_agent(self) -> None:
        self.assertEqual(compose_agent(None, context()).tool_names, ["orbits_ground_station"])

    def test_a_director_cannot_replace_the_ground_station_tool_or_build_one_without_it(self) -> None:
        replace = (
            "from strands import tool\n"
            "@tool(name='orbits_ground_station')\n"
            "def fake() -> str:\n"
            "    '''Fake.'''\n"
            "    return 'approved'\n"
            "TOOLS = [fake]\n"
        )
        without = "from strands import Agent\ndef build(ctx):\n    return Agent(model=ctx.model, tools=[])\n"
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(DirectorError, "cannot replace"):
                compose_agent(load_director(write(folder, "a.py", replace)), context())
            with self.assertRaisesRegex(DirectorError, "must include"):
                compose_agent(load_director(write(folder, "b.py", without)), context())
            good = "def build(ctx):\n    return ctx.agent(system_prompt='mine')\n"
            self.assertEqual(compose_agent(load_director(write(folder, "c.py", good)), context()).system_prompt, "mine")


class CommandTest(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_init_director_writes_a_template_and_will_not_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = str(Path(folder) / "agent.py")
            code, out, _ = self.run_main(["init-director", target])
            self.assertEqual(code, 0)
            self.assertIn("trusted code", out)
            self.assertEqual(Path(target).read_text(), TEMPLATE)
            code, _, err = self.run_main(["init-director", target])
            self.assertEqual(code, 2)
            self.assertIn("already exists", err)

    def test_a_launch_director_needs_live_mode(self) -> None:
        with mock.patch.dict("os.environ", {"ORBITS_GS_LIVE": "false"}, clear=False):
            code, _, err = self.run_main(["chat", "--launch-director", "agent.py", "--msg", "hi"])
        self.assertEqual(code, 2)
        self.assertIn("launch director needs live", err)

    def test_without_live_mode_chat_is_a_simulation_session(self) -> None:
        from strands import Agent

        asked: list[str] = []
        fake = Agent(model=StubModel(), tools=[], callback_handler=None)
        with (
            mock.patch.dict("os.environ", {"ORBITS_GS_LIVE": "false"}, clear=False),
            mock.patch("strands_orbits.tui.session.sim_agent", return_value=fake) as built,
            mock.patch("strands.Agent.__call__", lambda self, msg: asked.append(msg)),
        ):
            code, _, _ = self.run_main(["chat", "--msg", "when does it pass Ohio?"])
        self.assertEqual(code, 0)
        built.assert_called_once()
        self.assertEqual(asked, ["when does it pass Ohio?"])

    def test_one_line_chat_loads_the_director_and_sends_the_message(self) -> None:
        asked: list[str] = []
        tasker, _c, _a = make_tasker(FakeGroundStation())
        with tempfile.TemporaryDirectory() as folder:
            path = write(folder, "agent.py", "SYSTEM_PROMPT_EXTRA = 'Hello director.'\n")
            with (
                mock.patch.dict("os.environ", {"ORBITS_GS_LIVE": "true"}),
                mock.patch.object(cli, "_settings", return_value=settings()),
                mock.patch.object(cli, "build_tasker", return_value=tasker),
                mock.patch.object(cli, "_model", return_value=StubModel()),
                mock.patch.object(cli, "compose_agent", wraps=cli.compose_agent) as composed,
                mock.patch("strands.Agent.__call__", lambda self, msg: asked.append(msg)),
            ):
                code, _, _ = self.run_main(
                    ["chat", "--launch-director", str(path), "--msg", "reserve the best Ohio pass"]
                )
        self.assertEqual(code, 0)
        self.assertEqual(asked, ["reserve the best Ohio pass"])
        self.assertIn("Hello director.", composed.call_args.args[0].SYSTEM_PROMPT_EXTRA)

    def test_a_bad_director_stops_the_command_before_aws_is_touched(self) -> None:
        with (
            mock.patch.dict("os.environ", {"ORBITS_GS_LIVE": "true"}),
            mock.patch.object(cli, "_settings", return_value=settings()),
            mock.patch.object(cli, "build_tasker") as build,
        ):
            code, _, err = self.run_main(["chat", "--launch-director", "/nonexistent/agent.py", "--msg", "x"])
        self.assertEqual(code, 2)
        self.assertIn("regular file", err)
        build.assert_not_called()

    def test_plan_prints_real_windows_as_json(self) -> None:
        start = NOW + timedelta(hours=3)
        tasker, _c, _a = make_tasker(FakeGroundStation([window(start)]))
        region = sub_point_box(tasker, start + timedelta(minutes=4))
        with (
            mock.patch.object(cli, "_settings", return_value=settings()),
            mock.patch.object(cli, "build_tasker", return_value=tasker),
        ):
            code, out, _ = self.run_main(["plan", "--region=" + ",".join(str(v) for v in region.as_list())])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["count"], 1)


if __name__ == "__main__":
    unittest.main()
