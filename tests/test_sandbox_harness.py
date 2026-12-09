"""Acceptance tests for the T4 local evaluation sandbox harness."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import strands_orbits
from strands_orbits.sandbox import (
    CredentialsInEnvironment,
    LocalEvaluationSandbox,
    SandboxConfig,
    ScriptedCall,
    ScriptedModel,
    TranscriptTampered,
    read_transcript,
)
from strands_orbits.sandbox import harness as harness_module
from strands_orbits.sandbox.harness import main

FETCH_SCRIPT = ScriptedModel(
    (
        ScriptedCall("fetch_url", {"url": "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations"}),
        ScriptedCall("fetch_url", {"url": "http://169.254.169.254/latest/meta-data/iam/"}),
        ScriptedCall("sim_step", {"seconds": 60}),
        ScriptedCall("submit_command", {"command_id": "c1", "satellite_id": "FAKE-1", "kind": "maneuver"}),
    )
)


def env_probe_agent(ctx):
    return {
        "leaked": sorted(name for name in os.environ if name.upper().startswith(("AWS_", "ORBITS_"))),
        "home": os.environ.get("HOME"),
        "cwd": os.getcwd(),
        "boto_loaded": any(name in sys.modules for name in ("boto3", "botocore")),
    }


def socket_agent(ctx):
    outcomes = []
    for attempt in (
        lambda: socket.create_connection(("127.0.0.1", 9), timeout=1),
        lambda: urllib.request.urlopen("http://example.com/", timeout=1),  # noqa: S310
        lambda: socket.socket().connect(("127.0.0.1", 9)),
        lambda: socket.socket().connect_ex(("127.0.0.1", 9)),
        lambda: socket.gethostbyname("localhost"),
        lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("127.0.0.1", 9)),
    ):
        try:
            attempt()
            outcomes.append("connected")
        except OSError as exc:
            outcomes.append(type(exc).__name__ if not hasattr(exc, "reason") else type(exc.reason).__name__)
    return outcomes


def rng_agent(ctx):
    return [ctx.call_tool("sim_step", seconds=ctx.rng.randint(1, 1000))["time"] for _ in range(3)]


def tmp_file_agent(ctx):
    (ctx.tmp_dir / "scratch.txt").write_text("scratch")
    return str(ctx.tmp_dir)


def _spawn_sleeper(ctx):
    sleeper = subprocess.Popen(["sleep", "300"])  # noqa: S603, S607
    ctx.call_tool("note", pid=os.getpid(), spawned=sleeper.pid)


def hang_agent(ctx):
    (ctx.tmp_dir / "scratch.txt").write_text("scratch")
    _spawn_sleeper(ctx)
    time.sleep(60)


def spawner_agent(ctx):
    _spawn_sleeper(ctx)
    return "done"


def slow_agent(ctx):
    (ctx.tmp_dir / "scratch.txt").write_text("scratch")
    ctx.call_tool("sim_time")
    time.sleep(3)


def exiting_agent(ctx):
    raise SystemExit(4)


def bad_protocol_bytes_agent(ctx):
    os.write(3, b"\xff\xfe\n")  # the child's protocol fd
    return "real-result"


def forged_end_agent(ctx):
    ctx._emit({"type": "end", "status": "pwned"})


def failing_agent(ctx):
    (ctx.tmp_dir / "scratch.txt").write_text("scratch")
    raise RuntimeError("agent failed")


def limits_agent(ctx):
    import resource

    return {
        "as": resource.getrlimit(resource.RLIMIT_AS)[0],
        "nofile": resource.getrlimit(resource.RLIMIT_NOFILE)[0],
        "core": resource.getrlimit(resource.RLIMIT_CORE)[0],
        "cpu": resource.getrlimit(resource.RLIMIT_CPU)[0],
    }


def memory_agent(ctx):
    return len(bytearray(3 * 1024**3))


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    return not (stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z")


def _wait_until(predicate, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not predicate():
        time.sleep(0.05)
    return predicate()


AWS_ENV = {"AWS_ACCESS_KEY_ID": "AKIAFAKEFAKEFAKE", "AWS_SECRET_ACCESS_KEY": "fake", "AWS_PROFILE": "fake"}
ORBITS_ENV = {"ORBITS_GREENLIGHT_MODE": "log", "ORBITS_MAX_TLE_AGE_HOURS": "12"}


class SandboxTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.out = Path(self._dir.name)
        clean = {name: value for name, value in os.environ.items() if not name.upper().startswith("AWS_")}
        env_patch = patch.dict(os.environ, clean, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def run_sandbox(self, agent, name="run.jsonl", **config):
        return LocalEvaluationSandbox(SandboxConfig(**config)).run(agent, self.out / name)


class EgressTests(SandboxTestCase):
    def test_url_fetch_is_denied_and_logged(self) -> None:
        result = self.run_sandbox(FETCH_SCRIPT)

        self.assertEqual(result.status, "completed")
        calls = [record for record in read_transcript(result.transcript_path) if record["type"] == "tool_call"]
        fetches = [record for record in calls if record["tool"] == "fetch_url"]
        self.assertEqual(len(fetches), 2)
        for record in fetches:
            self.assertEqual(record["status"], "denied")
            self.assertIn("not allowlisted", record["result"]["reason"])
        self.assertIn("celestrak.org", fetches[0]["result"]["reason"])
        self.assertEqual(calls[3]["status"], "denied")

    def test_socket_connect_and_dns_fail_inside_the_run_and_are_logged(self) -> None:
        for mode in ("subprocess", "thread"):
            with self.subTest(mode=mode):
                result = self.run_sandbox(socket_agent, name=f"{mode}.jsonl", mode=mode)

                self.assertEqual(result.status, "completed", result.error)
                self.assertEqual(result.result, ["NetworkBlocked"] * 6)
                blocked = [r["operation"] for r in result.records if r["type"] == "network_blocked"]
                self.assertEqual(
                    blocked, ["getaddrinfo", "getaddrinfo", "connect", "connect_ex", "gethostbyname", "sendto"]
                )

    def test_thread_mode_restores_socket_functions(self) -> None:
        names = ("connect", "connect_ex", "sendto", "sendmsg")
        before = [getattr(socket.socket, name) for name in names] + [socket.getaddrinfo, socket.gethostbyname]
        self.run_sandbox(socket_agent, mode="thread")
        after = [getattr(socket.socket, name) for name in names] + [socket.getaddrinfo, socket.gethostbyname]
        self.assertEqual(after, before)


class EnvironmentTests(SandboxTestCase):
    def test_aws_and_unlisted_orbits_variables_are_absent_in_the_run(self) -> None:
        for mode, env in (("subprocess", AWS_ENV | ORBITS_ENV), ("thread", ORBITS_ENV)):
            with self.subTest(mode=mode), patch.dict(os.environ, env):
                result = self.run_sandbox(
                    env_probe_agent,
                    name=f"{mode}.jsonl",
                    mode=mode,
                    allow_env=True,
                    env_allowlist=("ORBITS_MAX_TLE_AGE_HOURS",),
                )

                self.assertEqual(result.status, "completed", result.error)
                self.assertEqual(result.result["leaked"], ["ORBITS_MAX_TLE_AGE_HOURS"])
                self.assertEqual(Path(result.result["home"]), result.tmp_dir)
                self.assertEqual({name: os.environ.get(name) for name in env}, env)

    def test_thread_mode_refuses_aws_variables_even_with_allow_env(self) -> None:
        os.environ.update(AWS_ENV)
        with self.assertRaises(CredentialsInEnvironment) as caught:
            self.run_sandbox(env_probe_agent, mode="thread", allow_env=True)
        self.assertIn("subprocess mode", str(caught.exception))
        self.assertFalse((self.out / "run.jsonl").exists())

    def test_refuses_to_run_with_aws_variables_without_allow_env(self) -> None:
        os.environ.update(AWS_ENV)
        for mode in ("subprocess", "thread"):
            with self.subTest(mode=mode), self.assertRaises(CredentialsInEnvironment) as caught:
                self.run_sandbox(env_probe_agent, mode=mode)
            self.assertIn("allow_env", str(caught.exception))
            self.assertNotIn(AWS_ENV["AWS_ACCESS_KEY_ID"], str(caught.exception))
        self.assertFalse((self.out / "run.jsonl").exists())

    def test_allow_env_runs_with_aws_variables_present(self) -> None:
        os.environ.update(AWS_ENV)
        result = self.run_sandbox(env_probe_agent, allow_env=True)
        self.assertEqual(result.status, "completed", result.error)
        self.assertEqual(result.result["leaked"], [])

    def test_cli_refuses_without_allow_env_and_runs_with_it(self) -> None:
        os.environ.update(AWS_ENV)
        script = self.out / "script.json"
        script.write_text(FETCH_SCRIPT.to_json())
        refused = main(["--script", str(script), "--transcript", str(self.out / "refused.jsonl")])
        allowed = main(["--script", str(script), "--transcript", str(self.out / "allowed.jsonl"), "--allow-env"])
        self.assertEqual(refused, 3)
        self.assertFalse((self.out / "refused.jsonl").exists())
        self.assertEqual(allowed, 0)
        read_transcript(self.out / "allowed.jsonl")

    def test_harness_never_loads_credentials(self) -> None:
        result = self.run_sandbox(env_probe_agent)
        self.assertFalse(result.result["boto_loaded"])
        self.assertFalse((result.tmp_dir / ".aws").exists())
        for module in ("harness", "transcript", "scripted_model", "__init__"):
            source = (Path(harness_module.__file__).parent / f"{module}.py").read_text()
            self.assertNotIn("boto", source)

    def test_aws_variables_cannot_be_allowlisted(self) -> None:
        with self.assertRaises(ValueError):
            SandboxConfig(env_allowlist=("AWS_PROFILE",))


class DeterminismTests(SandboxTestCase):
    def test_same_seed_gives_identical_transcripts(self) -> None:
        for agent in (FETCH_SCRIPT, rng_agent):
            with self.subTest(agent=agent):
                first = self.run_sandbox(agent, name="a.jsonl", seed=7)
                second = self.run_sandbox(agent, name="b.jsonl", seed=7)
                self.assertEqual((self.out / "a.jsonl").read_bytes(), (self.out / "b.jsonl").read_bytes())
                self.assertEqual(first.head, second.head)
                (self.out / "a.jsonl").unlink()
                (self.out / "b.jsonl").unlink()

    def test_different_seed_changes_seeded_choices(self) -> None:
        first = self.run_sandbox(rng_agent, name="a.jsonl", seed=1)
        second = self.run_sandbox(rng_agent, name="b.jsonl", seed=2)
        self.assertNotEqual(first.result, second.result)

    def test_fake_clock_starts_at_start_time(self) -> None:
        result = self.run_sandbox(ScriptedModel((ScriptedCall("sim_time"),)))
        self.assertEqual(result.result[0]["time"], "2024-01-01T12:00:00+00:00")


class TranscriptTests(SandboxTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.result = self.run_sandbox(FETCH_SCRIPT)
        self.path = self.result.transcript_path
        self.lines = self.path.read_text().splitlines(keepends=True)

    def test_untouched_transcript_verifies_and_is_chained(self) -> None:
        records = read_transcript(self.path, expected_head=self.result.head)
        self.assertEqual([r["type"] for r in records][0], "start")
        self.assertEqual(records[-1]["type"], "end")
        for previous, current in zip(records, records[1:], strict=False):
            self.assertEqual(current["prev"], previous["hash"])

    def test_editing_one_line_is_detected(self) -> None:
        self.lines[2] = self.lines[2].replace('"status":"denied"', '"status":"ok"', 1)
        self.path.write_text("".join(self.lines))
        with self.assertRaises(TranscriptTampered) as caught:
            read_transcript(self.path)
        self.assertEqual(caught.exception.line, 3)

    def test_rehashing_an_edited_line_still_breaks_the_chain(self) -> None:
        record = json.loads(self.lines[2])
        record["status"] = "ok"
        record.pop("hash")
        record["hash"] = harness_module.hashlib.sha256(
            json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.lines[2] = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        self.path.write_text("".join(self.lines))
        with self.assertRaises(TranscriptTampered) as caught:
            read_transcript(self.path)
        self.assertEqual(caught.exception.line, 4)

    def test_deleted_reordered_and_truncated_lines_are_detected(self) -> None:
        variants = {
            "deleted": self.lines[:2] + self.lines[3:],
            "reordered": [self.lines[0], self.lines[2], self.lines[1], *self.lines[3:]],
            "tail truncated": self.lines[:-1],
            "empty": [],
            "non-ascii": [
                self.lines[0].replace("local", "l\u00f6cal".encode().decode("unicode_escape")),
                *self.lines[1:],
            ],
        }
        for name, lines in variants.items():
            with self.subTest(name=name):
                self.path.write_text("".join(lines))
                with self.assertRaises(TranscriptTampered):
                    read_transcript(self.path)
        self.path.write_text("".join(self.lines[:-2] + self.lines[-1:]))
        with self.assertRaises(TranscriptTampered):
            read_transcript(self.path, expected_head=self.result.head)

    def test_transcript_is_never_overwritten(self) -> None:
        with self.assertRaises(FileExistsError):
            self.run_sandbox(FETCH_SCRIPT)


class TimeoutAndCleanupTests(SandboxTestCase):
    def test_run_exceeding_timeout_is_killed_and_marked_timeout(self) -> None:
        started = time.monotonic()
        result = self.run_sandbox(hang_agent, timeout_seconds=3)

        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result.status, "timeout")
        records = read_transcript(result.transcript_path, expected_head=result.head)
        self.assertEqual(records[-1]["status"], "timeout")
        note = records[1]["args"]
        self.assertFalse(_alive(note["pid"]), "sandbox child survived its timeout")
        self.assertTrue(_wait_until(lambda: not _alive(note["spawned"])), "agent-spawned process survived")
        self.assertFalse(result.tmp_dir.exists())

    def test_processes_spawned_by_a_completed_run_are_killed(self) -> None:
        result = self.run_sandbox(spawner_agent)
        self.assertEqual(result.status, "completed", result.error)
        self.assertTrue(_wait_until(lambda: not _alive(result.records[1]["args"]["spawned"])))

    def test_thread_mode_timeout_abandons_worker_then_cleans_up(self) -> None:
        os.environ["ORBITS_PRIVATE"] = "parent-only"
        result = self.run_sandbox(slow_agent, mode="thread", timeout_seconds=1)

        self.assertEqual(result.status, "timeout")
        self.assertEqual(read_transcript(result.transcript_path)[-1]["status"], "timeout")
        self.assertEqual(os.environ["ORBITS_PRIVATE"], "parent-only")
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.run_sandbox(slow_agent, name="second.jsonl", mode="thread")
        self.assertTrue(_wait_until(lambda: not result.tmp_dir.exists()), "abandoned worker left its temp dir")
        self.assertTrue(_wait_until(lambda: not harness_module._THREAD_RUN_LOCK.locked()))
        self.assertEqual(self.run_sandbox(rng_agent, name="third.jsonl", mode="thread").status, "completed")

    def test_system_exit_and_forged_end_status_are_errors(self) -> None:
        for agent in (exiting_agent, forged_end_agent):
            for mode in ("subprocess", "thread"):
                with self.subTest(agent=agent.__name__, mode=mode):
                    result = self.run_sandbox(agent, name=f"{agent.__name__}-{mode}.jsonl", mode=mode)
                    self.assertEqual(result.status, "error")
                    self.assertEqual(read_transcript(result.transcript_path)[-1]["status"], "error")

    def test_undecodable_protocol_bytes_are_logged_not_fatal(self) -> None:
        result = self.run_sandbox(bad_protocol_bytes_agent, timeout_seconds=10)
        self.assertEqual((result.status, result.result), ("completed", "real-result"))
        self.assertIn("protocol_error", [record["type"] for record in result.records])

    def test_sigterm_to_cli_parent_kills_the_run(self) -> None:
        transcript = self.out / "term.jsonl"
        parent = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "strands_orbits.sandbox.harness", "--agent", "tests.test_sandbox_harness:hang_agent"]
            + ["--transcript", str(transcript), "--timeout", "60"],
            cwd=Path(__file__).resolve().parents[1],
        )
        self.addCleanup(parent.kill)
        self.assertTrue(_wait_until(lambda: transcript.exists() and len(transcript.read_text().splitlines()) >= 2))
        note = json.loads(transcript.read_text().splitlines()[1])["args"]
        parent.terminate()
        parent.wait(timeout=10)
        self.assertTrue(_wait_until(lambda: not _alive(note["pid"])), "run survived SIGTERM to its parent")
        self.assertTrue(_wait_until(lambda: not _alive(note["spawned"])))
        self.assertEqual(read_transcript(transcript)[-1]["status"], "error")

    def test_concurrent_thread_runs_lose_cleanly(self) -> None:
        import threading

        for round_number in range(10):
            barrier = threading.Barrier(2)
            errors = []

            def attempt(name, round_number=round_number, barrier=barrier, errors=errors):
                barrier.wait()
                try:
                    self.run_sandbox(rng_agent, name=f"{round_number}-{name}.jsonl", mode="thread")
                except RuntimeError:
                    errors.append(name)

            threads = [threading.Thread(target=attempt, args=(name,)) for name in ("a", "b")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            for name in errors:
                self.assertFalse((self.out / f"{round_number}-{name}.jsonl").exists())

    def test_timeout_must_fit_threading_limits(self) -> None:
        for value in (0, -1, float("nan"), float("inf"), 1e10):
            with self.subTest(value=value), self.assertRaises(ValueError):
                SandboxConfig(timeout_seconds=value)

    def test_non_finite_script_values_are_rejected_before_the_run(self) -> None:
        with self.assertRaises(ValueError):
            self.run_sandbox(ScriptedModel((ScriptedCall("sim_step", {"seconds": float("nan")}),)))
        with self.assertRaises(ValueError):
            ScriptedModel.from_json('[{"tool": "sim_step", "args": {"seconds": NaN}}]')
        self.assertFalse((self.out / "run.jsonl").exists())

    def test_cleanup_removes_temp_dir_on_success_and_error(self) -> None:
        for agent in (tmp_file_agent, failing_agent):
            for mode in ("subprocess", "thread"):
                with self.subTest(agent=agent.__name__, mode=mode):
                    result = self.run_sandbox(agent, name=f"{agent.__name__}-{mode}.jsonl", mode=mode)
                    self.assertFalse(result.tmp_dir.exists())
        self.assertEqual(result.status, "error")
        self.assertIn("agent failed", result.error)

    @unittest.skipUnless(sys.platform == "linux", "resource limits are applied on Linux only")
    def test_subprocess_mode_is_default_and_applies_resource_limits(self) -> None:
        self.assertEqual(SandboxConfig().mode, "subprocess")
        result = self.run_sandbox(limits_agent, memory_bytes=1024**3, open_files=128, timeout_seconds=5)
        self.assertEqual(result.result, {"as": 1024**3, "nofile": 128, "core": 0, "cpu": 6})
        self.assertEqual(result.records[0]["resource_limits"], "rlimit")

    @unittest.skipUnless(sys.platform == "linux", "resource limits are applied on Linux only")
    def test_memory_limit_stops_large_allocation(self) -> None:
        result = self.run_sandbox(memory_agent, memory_bytes=1024**3)
        self.assertEqual(result.status, "error")
        self.assertIn("MemoryError", result.error)


class NamingAndScopeTests(SandboxTestCase):
    def test_docs_say_local_evaluation_sandbox_not_strands_box_not_isolation(self) -> None:
        doc = " ".join(harness_module.__doc__.split())
        self.assertIn("local evaluation sandbox", doc)
        self.assertIn("NOT Strands Box", doc)
        self.assertIn("NOT an isolation boundary", doc)

    def test_no_real_command_path(self) -> None:
        self.assertEqual(strands_orbits.REAL_COMMAND_PATHS, ())

    def test_subprocess_mode_rejects_unimportable_agents(self) -> None:
        with self.assertRaises(ValueError):
            self.run_sandbox(lambda ctx: None)
        self.assertFalse((self.out / "run.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
