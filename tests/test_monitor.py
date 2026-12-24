"""Monitoring a downlink: when it wakes up, what it checks, what it may do, and the monitor_downlink skill."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from strands_orbits import cli, monitor, monitor_agent
from strands_orbits.errors import OrbitsError
from strands_orbits.ledger import Ledger
from strands_orbits.monitor import CronTab, MonitorError, MonitorPlan, PlanStore, run_check, schedule
from tests.test_servers import CONTACT, pipeline

ERRORS = (OrbitsError, ValueError, OSError)
START = datetime(2026, 12, 20, 7, 37, tzinfo=UTC)
END = START + timedelta(minutes=9)


def plan(**changes: Any) -> MonitorPlan:
    base: dict[str, Any] = {
        "contact_id": CONTACT,
        "start": START.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": END.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    base.update(changes)
    return MonitorPlan(**base)


class FakeCrontab:
    def __init__(self, text: str = "") -> None:
        self.text, self.fail = text, False

    def __call__(self, command: list[str], **kwargs: Any) -> Any:
        if command == ["crontab", "-l"]:
            return mock.Mock(returncode=0 if self.text else 1, stdout=self.text, stderr="")
        if self.fail:
            return mock.Mock(returncode=1, stdout="", stderr="no cron here")
        self.text = kwargs["input"]
        return mock.Mock(returncode=0, stdout="", stderr="")


class ScheduleTest(unittest.TestCase):
    def test_it_wakes_five_minutes_around_the_contact_and_once_more_later(self) -> None:
        checks = schedule(START, END)
        self.assertEqual([c.phase for c in checks], ["preflight", "capture", "settle"])
        self.assertEqual(checks[0].at, START - timedelta(minutes=5))
        self.assertEqual(checks[1].at, END + timedelta(minutes=5))
        self.assertEqual(checks[2].at, END + timedelta(minutes=20))

    def test_the_margin_is_adjustable_within_limits(self) -> None:
        self.assertEqual(schedule(START, END, 3)[0].at, START - timedelta(minutes=3))
        for bad in (0, 16):
            with self.assertRaises(MonitorError):
                schedule(START, END, bad)
        with self.assertRaises(MonitorError):
            schedule(END, START)

    def test_a_run_outside_its_time_is_refused_so_a_yearly_cron_line_cannot_misfire(self) -> None:
        p = plan()
        capture = schedule(START, END)[1].at
        self.assertTrue(monitor.due(p, "capture", capture))
        self.assertTrue(monitor.due(p, "capture", capture - timedelta(minutes=9)))
        self.assertFalse(monitor.due(p, "capture", capture + timedelta(days=365)))
        self.assertFalse(monitor.due(p, "capture", capture - timedelta(hours=3)))
        with self.assertRaises(MonitorError):
            monitor.due(p, "lunch", capture)

    def test_plans_validate(self) -> None:
        with self.assertRaises(ERRORS):
            MonitorPlan.from_json(json.dumps({**plan().__dict__, "contact_id": "../x"}))
        with self.assertRaises(MonitorError):  # unattended processing must name who allowed it
            MonitorPlan.from_json(json.dumps({**plan().__dict__, "auto_process": True}))


class CronTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.store = PlanStore(self.folder)
        self.runner = FakeCrontab("MAILTO=me\n0 1 * * * /usr/bin/backup\n")
        self.cron = CronTab(self.runner)
        self.zone = timezone(timedelta(hours=-5))
        self.now = START - timedelta(days=1)

    def install(self, **kw: Any) -> dict[str, Any]:
        with mock.patch("strands_orbits.monitor.Ledger"):
            return monitor.install(
                plan(**kw), self.store, self.cron, python="/opt/py", environ={}, zone=self.zone, now=self.now
            )

    def test_cron_lines_use_the_local_time_and_carry_a_tag(self) -> None:
        out = self.install()
        first, second, third = out["cron"]
        self.assertTrue(first.startswith("32 2 20 12 * "))  # 07:32 UTC is 02:32 at UTC-5
        self.assertTrue(second.startswith("51 2 20 12 * "))
        self.assertTrue(third.startswith("6 3 20 12 * "))
        self.assertIn(f"# strands-orbits:monitor:{CONTACT}:preflight", first)
        self.assertIn(f"monitor run --contact {CONTACT} --phase preflight", first)
        self.assertIn("/opt/py", first)

    def test_other_cron_entries_are_never_touched(self) -> None:
        self.install()
        self.assertIn("0 1 * * * /usr/bin/backup", self.runner.text)
        self.assertIn("MAILTO=me", self.runner.text)
        monitor.uninstall(CONTACT, self.store, self.cron)
        self.assertEqual(self.runner.text, "MAILTO=me\n0 1 * * * /usr/bin/backup\n")

    def test_installing_twice_replaces_it_never_doubles(self) -> None:
        self.install()
        self.install()
        self.assertEqual(self.runner.text.count("strands-orbits:monitor"), 3)

    def test_the_no_agent_choice_is_in_the_command(self) -> None:
        self.assertIn("--no-agent", self.install(agent=False)["cron"][0])
        self.assertNotIn("--no-agent", self.install(agent=True)["cron"][0])

    def test_a_contact_already_over_cannot_be_monitored(self) -> None:
        self.now = END + timedelta(days=1)
        with self.assertRaises(MonitorError):
            self.install()
        self.assertEqual(self.runner.text, "MAILTO=me\n0 1 * * * /usr/bin/backup\n")
        self.assertFalse(list(self.folder.glob("*.json")))

    def test_checks_already_past_are_left_out(self) -> None:
        self.now = START + timedelta(minutes=1)
        self.assertEqual(len(self.install()["cron"]), 2)

    def test_a_failing_crontab_is_reported(self) -> None:
        self.runner.fail = True
        with self.assertRaises(MonitorError):
            self.install()

    def test_the_saved_environment_has_settings_but_never_secrets(self) -> None:
        env = {
            "ORBITS_PIPELINE_BUCKET": "my bucket",
            "AWS_PROFILE": "mes",
            "ORBITS_GS_GEONEMO_TOKEN": "secret",
            "AWS_SECRET_ACCESS_KEY": "x",
            "AWS_SESSION_TOKEN": "x",
            "HOME": "/home/u",
        }
        text = monitor.env_snapshot(env)
        self.assertIn("export ORBITS_PIPELINE_BUCKET='my bucket'", text)
        self.assertIn("export AWS_PROFILE=mes", text)
        for banned in ("TOKEN", "SECRET", "HOME"):
            self.assertNotIn(banned, text)

    def test_the_env_file_is_private(self) -> None:
        self.install()
        path = self.folder / f"{CONTACT}.env"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class CheckTest(unittest.TestCase):
    def check(
        self, phase: str, *, at: datetime | None = None, p: MonitorPlan | None = None, **kw: Any
    ) -> tuple[dict[str, Any], Any, Ledger]:
        flow, clients, ledger = pipeline(**kw)
        when = (
            at
            or {
                "preflight": START - timedelta(minutes=5),
                "capture": END + timedelta(minutes=5),
                "settle": END + timedelta(minutes=20),
            }[phase]
        )
        return run_check(p or plan(), phase, flow, now=when), clients, ledger

    def test_a_clean_capture_is_ok(self) -> None:
        report, *_ = self.check("capture", captured=60_000_000)
        self.assertEqual(report["verdict"], "ok")
        self.assertIn("60000000 bytes captured", report["findings"])

    def test_no_data_after_the_contact_needs_attention_then_fails_at_the_last_look(self) -> None:
        self.assertEqual(self.check("capture", captured=0)[0]["verdict"], "attention")
        self.assertEqual(self.check("settle", captured=0)[0]["verdict"], "failed")

    def test_an_unfinished_contact_is_not_a_failure_at_capture_time(self) -> None:
        report, *_ = self.check("capture", status="PASS")
        self.assertEqual(report["verdict"], "attention")

    def test_a_failed_contact_is_failed(self) -> None:
        self.assertEqual(self.check("capture", status="FAILED")[0]["verdict"], "failed")

    def test_preflight_starts_a_stopped_receiver_and_says_so(self) -> None:
        report, clients, _ = self.check("preflight", status="SCHEDULED", ec2="stopped")
        self.assertEqual(clients.ec2.started, ["i-0123456789abcdef0"])
        self.assertEqual(report["verdict"], "attention")
        self.assertIn("started it now", report["receiver"])

    def test_a_running_receiver_is_left_alone(self) -> None:
        report, clients, _ = self.check("preflight", status="SCHEDULED", ec2="running")
        self.assertEqual((report["verdict"], clients.ec2.started), ("ok", []))

    def test_settle_without_permission_asks_a_person_and_starts_nothing(self) -> None:
        report, clients, _ = self.check("settle")
        self.assertEqual(report["verdict"], "attention")
        self.assertIn("a person must approve", report["next"])
        self.assertEqual(clients.stepfunctions.started, [])

    def test_settle_with_the_persons_permission_starts_one_run(self) -> None:
        report, clients, _ = self.check("settle", p=plan(auto_process=True, approved_by="alex"))
        self.assertEqual(report["processing"]["status"], "started")
        self.assertEqual(report["processing"]["approved_by"], "alex")
        self.assertEqual(len(clients.stepfunctions.started), 1)

    def test_settle_never_starts_a_second_run(self) -> None:
        report, clients, _ = self.check(
            "settle", p=plan(auto_process=True, approved_by="me"), runs=[("auto-1", "RUNNING")]
        )
        self.assertEqual(clients.stepfunctions.started, [])
        self.assertEqual(report["verdict"], "ok")

    def test_a_failed_run_is_reported_and_not_retried_by_itself(self) -> None:
        report, clients, _ = self.check(
            "settle", p=plan(auto_process=True, approved_by="me"), runs=[("auto-1", "FAILED")]
        )
        self.assertEqual((report["verdict"], clients.stepfunctions.started), ("failed", []))

    def test_no_data_means_no_processing_even_with_permission(self) -> None:
        report, clients, _ = self.check("settle", p=plan(auto_process=True, approved_by="me"), captured=0)
        self.assertEqual((report["verdict"], clients.stepfunctions.started), ("failed", []))

    def test_a_lookup_that_breaks_is_reported_not_raised(self) -> None:
        flow, clients, _ = pipeline()
        clients.groundstation.describe_contact = mock.Mock(side_effect=RuntimeError("AWS down"))
        report = run_check(plan(), "capture", flow, now=END + timedelta(minutes=5))
        self.assertEqual(report["verdict"], "attention")
        self.assertIn("RuntimeError", " ".join(report["findings"]))

    def test_the_wrong_time_is_skipped_unless_forced(self) -> None:
        flow, *_ = pipeline()
        self.assertEqual(run_check(plan(), "capture", flow, now=START + timedelta(days=365))["status"], "skipped")
        self.assertEqual(
            run_check(plan(), "capture", flow, now=START + timedelta(days=365), force=True)["phase"], "capture"
        )

    def test_every_check_is_written_to_the_ledger(self) -> None:
        _r, _c, ledger = self.check("capture")
        self.assertEqual(ledger.read(contact_id=CONTACT)[-1]["event"], "monitor_check")

    def test_the_last_check_ends_the_monitor(self) -> None:
        p = plan()
        self.assertTrue(monitor.finished(p, "settle", END))
        self.assertFalse(monitor.finished(p, "capture", END))
        self.assertTrue(monitor.finished(p, "capture", END + timedelta(hours=2)))


class AgentAndSkillTest(unittest.TestCase):
    def test_the_skill_is_a_real_skill_file(self) -> None:
        text = monitor_agent.skill_text()
        self.assertTrue(text.startswith("---\nname: monitor_downlink\n"))
        self.assertIn("description:", text.split("---")[1])
        for phase in ("preflight", "capture", "settle"):
            self.assertIn(phase, text)
        self.assertIn("Never call `start_processing` unless the plan says `auto_process` is true", text)
        self.assertEqual(monitor_agent.skill_names(), ["monitor_downlink", "purchasing", "setup"])

    def test_the_agent_may_start_processing_only_with_permission(self) -> None:
        self.assertNotIn("start_processing", monitor_agent.allowed_orchestration(plan()))
        self.assertIn(
            "start_processing", monitor_agent.allowed_orchestration(plan(auto_process=True, approved_by="me"))
        )
        for tool in monitor_agent.ORCHESTRATION_TOOLS + monitor_agent.GEOPROCESSING_TOOLS:
            self.assertNotIn(tool, {"schedule_monitor", "cancel_monitor", "reserve_pass", "order_imagery"})

    def test_the_message_carries_the_report_and_the_plan(self) -> None:
        text = monitor_agent.message_for(plan(auto_process=True, approved_by="alex"), "settle", {"verdict": "ok"})
        for expected in (CONTACT, "settle", "auto_process=true", "approved by alex", '"verdict": "ok"'):
            self.assertIn(expected, text)

    def test_run_agent_opens_and_closes_every_client_and_returns_the_answer(self) -> None:
        client, agent = mock.MagicMock(), mock.Mock(return_value="all good")
        out = monitor_agent.run_agent(
            plan(), "capture", {"verdict": "ok"}, factory=lambda p, m: (agent, [client, client])
        )
        self.assertEqual(out, "all good")
        self.assertEqual((client.__enter__.call_count, client.__exit__.call_count), (2, 2))
        self.assertIn(CONTACT, agent.call_args.args[0])

    def test_clients_are_closed_even_when_the_agent_fails(self) -> None:
        client, agent = mock.MagicMock(), mock.Mock(side_effect=RuntimeError("no model"))
        with self.assertRaises(RuntimeError):
            monitor_agent.run_agent(plan(), "capture", {}, factory=lambda p, m: (agent, [client]))
        self.assertEqual(client.__exit__.call_count, 1)

    def test_a_skill_can_be_copied_to_a_skills_folder_but_not_over_one(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = monitor_agent.install_skill("monitor_downlink", Path(folder))
            self.assertTrue((target / "SKILL.md").is_file())
            with self.assertRaises(ERRORS):
                monitor_agent.install_skill("monitor_downlink", Path(folder))
            with self.assertRaises(ERRORS):
                monitor_agent.install_skill("../etc", Path(folder))


class CliTest(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
            return cli.main(argv), out.getvalue()

    def test_skill_commands(self) -> None:
        code, text = self.run_main(["skill", "list"])
        self.assertEqual(code, 0)
        self.assertIn("monitor_downlink", text)
        self.assertIn("setup", text)
        self.assertIn("name: monitor_downlink", self.run_main(["skill", "show", "monitor_downlink"])[1])
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_main(["skill", "install", "monitor_downlink", "--to", folder])[0], 0)
            self.assertEqual(self.run_main(["skill", "install", "monitor_downlink", "--to", folder])[0], 2)

    def test_the_mcp_command_serves_the_named_server(self) -> None:
        with mock.patch("strands_orbits.servers.base.serve") as serve:
            self.assertEqual(self.run_main(["mcp", "orchestration", "--http", "8123"])[0], 0)
        self.assertEqual(serve.call_args.kwargs, {"http_port": 8123})

    def test_monitor_list_shows_what_is_installed(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", {"ORBITS_STATE_DIR": folder}):
            runner = FakeCrontab("")
            with mock.patch("strands_orbits.monitor.subprocess.run", runner):
                code, text = self.run_main(["monitor", "list"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text), {"monitors": [], "cron": []})


class MonitorCommandTest(unittest.TestCase):
    """The glue in `strands-orbits monitor ...`, with the AWS clients, crontab and agent replaced."""

    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp()
        self.flow, self.clients, _ledger = pipeline()
        self.crontab = FakeCrontab("")
        patches = [
            mock.patch.dict("os.environ", {"ORBITS_STATE_DIR": self.folder, "ORBITS_NO_PROMPT": "1"}),
            mock.patch("strands_orbits.pipeline.aws_pipeline_clients", return_value=self.clients),
            mock.patch("strands_orbits.pipeline.PipelineSettings.from_env", return_value=self.flow.settings),
            mock.patch("strands_orbits.monitor.subprocess.run", self.crontab),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_main(self, argv: list[str]) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
            return cli.main(argv), out.getvalue()

    def test_install_reads_the_contact_window_and_writes_cron_lines(self) -> None:
        self.clients.groundstation.start = datetime.now(UTC) + timedelta(days=3)
        code, text = self.run_main(["monitor", "install", "--contact", CONTACT])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["status"], "installed")
        self.assertEqual(self.crontab.text.count("strands-orbits:monitor"), 3)
        listed = json.loads(self.run_main(["monitor", "list"])[1])
        self.assertEqual(listed["monitors"][0]["contact_id"], CONTACT)
        self.assertFalse(listed["monitors"][0]["auto_process"])

    def test_auto_process_asks_a_person_and_a_no_stops_the_install(self) -> None:
        self.clients.groundstation.start = datetime.now(UTC) + timedelta(days=3)
        with mock.patch("strands_orbits.groundstation.TerminalApprover.approve", return_value=None):
            code, _ = self.run_main(["monitor", "install", "--contact", CONTACT, "--auto-process"])
        self.assertEqual(code, 2)
        self.assertEqual(self.crontab.text, "")

    def test_run_prints_the_report_and_gives_the_agent_the_report(self) -> None:
        PlanStore().save(plan(contact_id=CONTACT))
        with mock.patch.object(monitor_agent, "run_agent", return_value="Looks fine.") as agent:
            code, text = self.run_main(["monitor", "run", "--contact", CONTACT, "--phase", "capture", "--force"])
        self.assertEqual(code, 0)
        self.assertIn('"verdict": "ok"', text)
        self.assertIn("Looks fine.", text)
        self.assertEqual(agent.call_args.args[2]["phase"], "capture")

    def test_a_failing_agent_never_hides_the_report(self) -> None:
        PlanStore().save(plan())
        with mock.patch.object(monitor_agent, "run_agent", side_effect=RuntimeError("no model access")):
            code, text = self.run_main(["monitor", "run", "--contact", CONTACT, "--phase", "capture", "--force"])
        self.assertEqual(code, 0)
        self.assertIn('"verdict": "ok"', text)
        self.assertIn("agent skipped: RuntimeError", text)

    def test_no_agent_skips_the_agent_and_a_bad_check_exits_nonzero(self) -> None:
        PlanStore().save(plan())
        self.clients.groundstation.status = "FAILED"
        with mock.patch.object(monitor_agent, "run_agent") as agent:
            code, _ = self.run_main(
                ["monitor", "run", "--contact", CONTACT, "--phase", "capture", "--force", "--no-agent"]
            )
        self.assertEqual(code, 1)
        agent.assert_not_called()

    def test_a_run_at_the_wrong_time_does_nothing(self) -> None:
        PlanStore().save(plan())
        with mock.patch.object(monitor_agent, "run_agent") as agent:
            code, text = self.run_main(["monitor", "run", "--contact", CONTACT, "--phase", "capture"])
        self.assertEqual(code, 0)
        self.assertIn("skipped", text)
        agent.assert_not_called()

    def test_the_last_check_removes_the_monitor(self) -> None:
        self.clients.groundstation.start = datetime.now(UTC) + timedelta(days=3)
        self.run_main(["monitor", "install", "--contact", CONTACT, "--no-agent"])
        self.run_main(["monitor", "run", "--contact", CONTACT, "--phase", "settle", "--force", "--no-agent"])
        self.assertNotIn("strands-orbits:monitor", self.crontab.text)
        self.assertEqual(json.loads(self.run_main(["monitor", "list"])[1])["monitors"], [])


if __name__ == "__main__":
    unittest.main()
