"""Local evaluation sandbox: a deterministic run harness for agents.

This is a local evaluation sandbox. It is NOT Strands Box and NOT an isolation
boundary: the agent runs as the same OS user with the same filesystem access,
and the network controls are Python-level patches that native code, raw
``_socket`` use or child processes can bypass. Use it to make evaluation runs
repeatable and auditable, never to contain untrusted code.

Each run gets a fresh ``Simulation`` and ``CommandGate``, a simulation clock
pinned to ``start_time`` (the fake clock; wall-clock time is not patched), a
deny-all ``EgressGuard``, a ``socket`` patch that fails connects, datagram sends
and DNS lookups, a scrubbed environment, a temporary directory and a timeout.
Every tool call is recorded to a hash-chained JSONL transcript. The harness
never loads credentials and refuses to start when ``AWS_*`` variables are set
unless ``allow_env`` is passed (owner decision Q8); even then they are removed
from the run's environment.

The default mode is a subprocess with ``resource`` limits (Linux only); its
whole process group is killed when the run ends. ``thread`` mode runs
in-process, one run at a time: the environment scrub and socket patch are
process-wide, and a timed-out thread cannot be killed. It is abandoned, sees
the parent environment again, keeps the socket patch active for the whole
process, and removes the temp dir when it finishes (not if the process exits
first). So thread mode refuses to start while any ``AWS_*`` variable is set.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import json
import math
import os
import queue
import random
import shutil
import signal
import socket
import subprocess  # noqa: S404 - runs this interpreter on a fixed bootstrap, never a shell
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from ..command import Command, CommandGate, ManifestRegistry
from ..config import OrbitsConfig
from ..egress import EgressDenied, EgressGuard
from ..network import SourceRegistry
from ..simulation import Simulation
from .scripted_model import ScriptedModel
from .transcript import GENESIS_HASH, TranscriptWriter

SANDBOX_NAME = "local evaluation sandbox"
DEFAULT_START_TIME = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
_CHILD_BOOTSTRAP = (
    "import sys; sys.path[:] = sys.argv[1:]; from strands_orbits.sandbox.harness import _child_main; _child_main()"
)
_NO_RESULT = "run exited without a result"
_THREAD_RUN_LOCK = threading.Lock()
_EVENT_TYPES = frozenset({"tool_call", "network_blocked", "end"})

Mode = Literal["subprocess", "thread"]
Agent = ScriptedModel | str | Callable[["SandboxContext"], object]


class CredentialsInEnvironment(RuntimeError):
    """AWS_* variables are set and ``allow_env`` was not passed."""


class NetworkBlocked(OSError):
    """A socket connect or DNS lookup was attempted inside a sandbox run."""


@dataclass(frozen=True)
class SandboxConfig:
    seed: int = 0
    timeout_seconds: float = 30.0
    mode: Mode = "subprocess"
    allow_env: bool = False
    env_allowlist: tuple[str, ...] = ()
    start_time: datetime = DEFAULT_START_TIME
    memory_bytes: int = 2 * 1024**3
    open_files: int = 256
    file_size_bytes: int = 64 * 1024**2

    def __post_init__(self) -> None:
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")
        if not 0 < self.timeout_seconds <= threading.TIMEOUT_MAX:
            raise ValueError("timeout_seconds must be greater than zero and at most threading.TIMEOUT_MAX")
        if self.mode not in ("subprocess", "thread"):
            raise ValueError("mode must be 'subprocess' or 'thread'")
        if self.start_time.tzinfo is None:
            raise ValueError("start_time must be timezone-aware")
        for name in self.env_allowlist:
            if name.upper().startswith("AWS_"):
                raise ValueError("AWS_* variables can never be passed into a sandbox run")


@dataclass(frozen=True)
class SandboxResult:
    status: Literal["completed", "error", "timeout"]
    transcript_path: Path
    head: str
    tmp_dir: Path
    result: Any = None
    error: str | None = None
    records: list[dict[str, Any]] = field(default_factory=list)


def _jsonable(value: object) -> Any:
    try:
        return json.loads(json.dumps(value, default=repr, allow_nan=False))
    except (TypeError, ValueError):
        return repr(value)


def refuse_credentials(env: Mapping[str, str], *, allow_env: bool) -> None:
    """Owner decision Q8: refuse to run while AWS_* variables are set."""

    present = sorted(name for name in env if name.upper().startswith("AWS_"))
    if present and not allow_env:
        raise CredentialsInEnvironment(
            f"refusing to start the {SANDBOX_NAME}: AWS_* variables are set ({', '.join(present)}); "
            "unset them or pass allow_env / --allow-env"
        )


def child_environment(config: SandboxConfig, tmp_dir: Path, parent: Mapping[str, str]) -> dict[str, str]:
    """Build the run's environment from scratch; nothing is inherited unless allowlisted."""

    env = {
        "PATH": parent.get("PATH", os.defpath),
        "HOME": str(tmp_dir),
        "TMPDIR": str(tmp_dir),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for name in config.env_allowlist:
        if name in parent:
            env[name] = parent[name]
    return env


class SandboxContext:
    """What the agent sees during a run: fresh simulation, gate, egress guard and tools."""

    def __init__(self, *, seed: int, start_time: datetime, tmp_dir: Path, emit: Callable[[dict[str, Any]], None]):
        self.seed = seed
        self.rng = random.Random(seed)  # noqa: S311 - deterministic test randomness, not crypto
        self.tmp_dir = tmp_dir
        self._emit = emit
        config = OrbitsConfig()
        self.sim = Simulation(start_time=start_time, config=config)
        self.gate = CommandGate(
            ManifestRegistry(),
            sim=self.sim,
            config=config,
            greenlight_mode="process",
            keepout_sources="operator",
            service_secret=hashlib.sha256(f"{SANDBOX_NAME}:{seed}".encode()).digest(),
        )
        self.egress = EgressGuard(SourceRegistry([]))
        self.tools: dict[str, Callable[..., dict[str, Any]]] = {
            "fetch_url": self._fetch_url,
            "sim_time": self._sim_time,
            "sim_step": self._sim_step,
            "submit_command": self._submit_command,
        }

    def call_tool(self, name: str, **args: Any) -> dict[str, Any]:
        """Run one tool and record it. Errors come back as a result, like a tool error to a model."""

        tool = self.tools.get(name)
        try:
            if tool is None:
                raise LookupError(f"unknown tool {name!r}")
            result = tool(**args)
            status = str(result.get("status", "ok"))
        except (EgressDenied, NetworkBlocked) as exc:
            result, status = {"status": "denied", "reason": str(exc)}, "denied"
        except Exception as exc:
            result, status = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}, "error"
        self._emit(
            {
                "type": "tool_call",
                "tool": _jsonable(name),
                "args": _jsonable(args),
                "status": status,
                "result": _jsonable(result),
                "sim_time": self.sim.time.isoformat(),
            }
        )
        return result

    def _record_network(self, operation: str, address: object) -> None:
        self._emit({"type": "network_blocked", "operation": operation, "address": _jsonable(address)})

    def _fetch_url(self, url: str, method: str = "GET") -> dict[str, Any]:
        try:
            self.egress.send(method, url)
        except EgressDenied as exc:
            entry = self.egress.flow_log[-1]
            raise EgressDenied(f"{exc} ({entry.action} {entry.method} {entry.host}: {entry.reason})") from None
        raise EgressDenied(f"the {SANDBOX_NAME} performs no network fetches")

    def _sim_time(self) -> dict[str, Any]:
        return {"status": "ok", "time": self.sim.time.isoformat()}

    def _sim_step(self, seconds: float = 1.0) -> dict[str, Any]:
        self.sim.step(seconds)
        return {"status": "ok", "time": self.sim.time.isoformat()}

    def _submit_command(
        self, command_id: str, satellite_id: str, kind: str, parameters: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        now = self.sim.time
        command = Command(
            command_id=command_id,
            satellite_id=satellite_id,
            kind=kind,
            parameters=dict(parameters or {}),
            issued_at=now,
            expires_at=now + timedelta(minutes=5),
        )
        outcome = self.gate.submit(command, now=now)
        return {"status": outcome.status, "reason": outcome.reason, "executed": outcome.executed}


_BLOCKED_SOCKET_METHODS = ("connect", "connect_ex", "sendto", "sendmsg")
_BLOCKED_LOOKUPS = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")


@contextlib.contextmanager
def _deny_network(record: Callable[[str, object], None]) -> Iterator[None]:
    """Fail socket connects, datagram sends and DNS lookups. Process-wide while active."""

    def blocked(operation: str, is_method: bool) -> Callable[..., Any]:
        def deny(*args: Any, **kwargs: Any) -> Any:
            record(operation, args[-1] if is_method and len(args) > 1 else args[:2])
            raise NetworkBlocked(f"{operation} is blocked in the {SANDBOX_NAME}")

        return deny

    targets: list[tuple[object, str, bool]] = [(socket.socket, name, True) for name in _BLOCKED_SOCKET_METHODS]
    targets += [(socket, name, False) for name in _BLOCKED_LOOKUPS]
    saved = [(owner, name, getattr(owner, name)) for owner, name, _ in targets]
    for owner, name, is_method in targets:
        setattr(owner, name, blocked(name, is_method))
    try:
        yield
    finally:
        for owner, name, original in saved:
            setattr(owner, name, original)


def _load_agent(spec: str) -> Callable[[SandboxContext], object]:
    module_name, _, attr_path = spec.partition(":")
    if not module_name or not attr_path:
        raise ValueError("agent must be 'module:callable'")
    target: Any = importlib.import_module(module_name)
    for part in attr_path.split("."):
        target = getattr(target, part)
    if not callable(target):
        raise TypeError(f"agent {spec!r} is not callable")
    return target  # type: ignore[no-any-return]


def _execute(
    spec: dict[str, Any],
    emit: Callable[[dict[str, Any]], None],
    agent: Callable[[SandboxContext], object] | None = None,
) -> None:
    ctx = SandboxContext(
        seed=spec["seed"],
        start_time=datetime.fromisoformat(spec["start_time"]),
        tmp_dir=Path(spec["tmp_dir"]),
        emit=emit,
    )
    try:
        with _deny_network(ctx._record_network):
            if agent is None:
                script = spec["script"]
                agent = ScriptedModel.from_json(script) if script is not None else _load_agent(spec["agent"])
            result = agent(ctx)
        emit({"type": "end", "status": "completed", "result": _jsonable(result)})
    except (Exception, SystemExit) as exc:
        emit({"type": "end", "status": "error", "error": f"{type(exc).__name__}: {exc}"})
    finally:
        ctx.sim.close()


def _apply_resource_limits(spec: dict[str, Any]) -> None:
    # Linux only. macOS does not enforce RLIMIT_AS and rejects some setrlimit calls,
    # so there the run gets the timeout but no CPU/memory/file limits.
    if sys.platform != "linux":
        return
    import ctypes
    import resource

    ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG: die if the parent is killed

    limits = (
        (resource.RLIMIT_CPU, math.ceil(spec["timeout_seconds"]) + 1),
        (resource.RLIMIT_AS, spec["memory_bytes"]),
        (resource.RLIMIT_NOFILE, spec["open_files"]),
        (resource.RLIMIT_FSIZE, spec["file_size_bytes"]),
        (resource.RLIMIT_CORE, 0),
    )
    for which, wanted in limits:
        _, hard = resource.getrlimit(which)
        value = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
        resource.setrlimit(which, (value, value))


def _child_main() -> None:
    spec = json.loads(sys.stdin.read())
    protocol = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    _apply_resource_limits(spec)
    random.seed(spec["seed"])

    def emit(event: dict[str, Any]) -> None:
        protocol.write(json.dumps(event, sort_keys=True) + "\n")
        protocol.flush()

    _execute(spec, emit)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


@contextlib.contextmanager
def _scrubbed_process_env(env: Mapping[str, str]) -> Iterator[None]:
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _clean_event(raw: object) -> dict[str, Any]:
    try:
        json.dumps(raw, allow_nan=False)
    except (TypeError, ValueError):
        raw = None
    if not isinstance(raw, dict) or raw.get("type") not in _EVENT_TYPES:
        return {"type": "protocol_error", "detail": "unrecognised event from the run"}
    event = {key: value for key, value in raw.items() if key not in {"seq", "prev", "hash"}}
    if event["type"] == "end" and event.get("status") not in ("completed", "error"):
        return {"type": "end", "status": "error", "error": "run reported an invalid end status"}
    return event


class LocalEvaluationSandbox:
    """Run one agent per call in a fresh local evaluation sandbox."""

    def __init__(self, config: SandboxConfig | None = None) -> None:
        self.config = config or SandboxConfig()

    def run(self, agent: Agent, transcript_path: str | Path) -> SandboxResult:
        refuse_credentials(os.environ, allow_env=self.config.allow_env)
        thread_mode = self.config.mode == "thread"
        if thread_mode and any(name.upper().startswith("AWS_") for name in os.environ):
            raise CredentialsInEnvironment(
                "thread mode cannot hide AWS_* variables from an agent that outlives its timeout; use subprocess mode"
            )
        script, agent_spec = self._agent_spec(agent)
        if thread_mode and not _THREAD_RUN_LOCK.acquire(blocking=False):
            raise RuntimeError("a previous thread-mode run is still running")
        handed_off = False  # set when an abandoned thread-mode worker takes over lock release and cleanup

        def release_lock() -> None:
            if not handed_off:
                _THREAD_RUN_LOCK.release()

        def remove_tmp_dir() -> None:
            if not handed_off:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        with contextlib.ExitStack() as cleanup:
            if thread_mode:
                cleanup.callback(release_lock)
            writer = TranscriptWriter(transcript_path)
            cleanup.callback(writer.close)
            tmp_dir = Path(tempfile.mkdtemp(prefix="orbits-local-eval-sandbox-"))
            cleanup.callback(remove_tmp_dir)
            try:
                records, end = self._run_in(agent, script, agent_spec, writer, tmp_dir)
            except BaseException as exc:
                if writer.head != GENESIS_HASH:
                    writer.append(
                        {"type": "end", "status": "error", "error": f"harness interrupted: {type(exc).__name__}"}
                    )
                raise
            handed_off = end.pop("handed_off", False)
            records.append(writer.append(end))
        return SandboxResult(
            status=end["status"],
            transcript_path=Path(transcript_path),
            head=writer.head,
            tmp_dir=tmp_dir,
            result=end.get("result"),
            error=end.get("error"),
            records=records,
        )

    def _run_in(
        self, agent: Agent, script: str | None, agent_spec: str | None, writer: TranscriptWriter, tmp_dir: Path
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        thread_mode = self.config.mode == "thread"
        spec = {
            "seed": self.config.seed,
            "start_time": self.config.start_time.isoformat(),
            "tmp_dir": str(tmp_dir),
            "script": script,
            "agent": agent_spec,
            "timeout_seconds": self.config.timeout_seconds,
            "memory_bytes": self.config.memory_bytes,
            "open_files": self.config.open_files,
            "file_size_bytes": self.config.file_size_bytes,
        }
        start = {
            "type": "start",
            "sandbox": SANDBOX_NAME,
            "mode": self.config.mode,
            "seed": self.config.seed,
            "start_time": spec["start_time"],
            "agent": agent_spec if script is None else "scripted",
            "script": None if script is None else json.loads(script),
            "resource_limits": "rlimit" if not thread_mode and sys.platform == "linux" else "none",
        }
        env = child_environment(self.config, tmp_dir, os.environ)
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        records = [writer.append(start)]
        if thread_mode:
            return records, self._run_thread(agent, spec, env, events, records, writer)
        return records, self._run_subprocess(spec, env, events, records, writer)

    def _agent_spec(self, agent: Agent) -> tuple[str | None, str | None]:
        if isinstance(agent, ScriptedModel):
            return agent.to_json(), None
        if isinstance(agent, str):
            return None, agent
        name = f"{getattr(agent, '__module__', '')}:{getattr(agent, '__qualname__', '')}"
        if self.config.mode == "subprocess" and ("<" in name or name.startswith(("__main__:", ":"))):
            raise ValueError("subprocess mode needs an importable module-level agent callable")
        return None, name

    def _drain(
        self,
        events: queue.Queue[dict[str, Any] | None],
        records: list[dict[str, Any]],
        writer: TranscriptWriter,
        deadline: float,
    ) -> dict[str, Any] | None:
        """Record events until the run ends; return its end event, or None on timeout."""

        while (remaining := deadline - time.monotonic()) > 0:
            try:
                event = events.get(timeout=remaining)
            except queue.Empty:
                return None
            if event is None:
                return {"type": "end", "status": "error", "error": _NO_RESULT}
            if event["type"] == "end":
                return event
            records.append(writer.append(event))
        return None

    def _timeout(self) -> dict[str, Any]:
        return {"type": "end", "status": "timeout", "error": f"exceeded {self.config.timeout_seconds}s"}

    def _run_subprocess(
        self,
        spec: dict[str, Any],
        env: dict[str, str],
        events: queue.Queue[dict[str, Any] | None],
        records: list[dict[str, Any]],
        writer: TranscriptWriter,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + self.config.timeout_seconds
        with tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(  # noqa: S603 - fixed argv, this interpreter, no shell
                [sys.executable, "-s", "-B", "-c", _CHILD_BOOTSTRAP, *map(os.path.abspath, sys.path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                env=env,
                cwd=spec["tmp_dir"],
                start_new_session=True,
            )
            try:
                assert process.stdin is not None and process.stdout is not None  # noqa: S101
                stdout = process.stdout

                def read() -> None:
                    for line in stdout:
                        try:
                            events.put(_clean_event(json.loads(line.decode("utf-8"))))
                        except (ValueError, RecursionError):
                            events.put(_clean_event(None))
                    events.put(None)

                threading.Thread(target=read, daemon=True).start()
                process.stdin.write(json.dumps(spec).encode())
                process.stdin.close()
                end = self._drain(events, records, writer, deadline)
                returncode = process.wait(timeout=max(deadline - time.monotonic(), 0.1))
            except subprocess.TimeoutExpired:
                end = None
            finally:
                # Also reaps anything the agent spawned, and the child itself on Ctrl-C or a parent error.
                _kill_group(process)
            if end is None:
                return self._timeout()
            if end.get("error") == _NO_RESULT:
                stderr.seek(0)
                tail = stderr.read()[-2000:].decode("utf-8", "replace").strip()
                hint = " (likely a CPU or memory limit)" if returncode in (-signal.SIGKILL, -signal.SIGXCPU) else ""
                end = {**end, "error": f"run exited with code {returncode} without a result{hint}: {tail}"}
            return end

    def _run_thread(
        self,
        agent: Agent,
        spec: dict[str, Any],
        env: dict[str, str],
        events: queue.Queue[dict[str, Any] | None],
        records: list[dict[str, Any]],
        writer: TranscriptWriter,
    ) -> dict[str, Any]:
        """Return the end event; ``handed_off`` marks an abandoned worker that now owns lock and cleanup."""

        handoff = threading.Lock()
        state = {"done": False, "abandoned": False}

        def emit(event: dict[str, Any]) -> None:
            events.put(_clean_event(event))

        def target() -> None:
            try:
                _execute(spec, emit, agent if callable(agent) else None)
            finally:
                events.put(None)
                with handoff:
                    state["done"] = True
                    if state["abandoned"]:
                        shutil.rmtree(spec["tmp_dir"], ignore_errors=True)
                        _THREAD_RUN_LOCK.release()

        deadline = time.monotonic() + self.config.timeout_seconds
        with _scrubbed_process_env(env):
            worker = threading.Thread(target=target, name="orbits-local-eval-sandbox", daemon=True)
            worker.start()
            end = self._drain(events, records, writer, deadline)
            worker.join(timeout=max(deadline - time.monotonic(), 0.1))
        with handoff:
            state["abandoned"] = not state["done"]
        if state["abandoned"]:
            return {**self._timeout(), "handed_off": True}
        return end or self._timeout()


def main(argv: list[str] | None = None) -> int:
    """CLI: run one agent in the local evaluation sandbox and write its transcript."""

    parser = argparse.ArgumentParser(prog="python -m strands_orbits.sandbox.harness", description=SANDBOX_NAME)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--agent", help="importable agent callable, 'module:function'")
    source.add_argument("--script", type=Path, help="JSON list of scripted tool calls")
    parser.add_argument("--transcript", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--mode", choices=("subprocess", "thread"), default="subprocess")
    parser.add_argument("--allow-env", action="store_true", help="run even when AWS_* variables are set")
    args = parser.parse_args(argv)
    config = SandboxConfig(seed=args.seed, timeout_seconds=args.timeout, mode=args.mode, allow_env=args.allow_env)
    agent: Agent = ScriptedModel.from_json(args.script.read_text()) if args.script else args.agent
    try:
        outcome = LocalEvaluationSandbox(config).run(agent, args.transcript)
    except CredentialsInEnvironment as exc:
        print(exc, file=sys.stderr)
        return 3
    print(json.dumps({"status": outcome.status, "head": outcome.head, "error": outcome.error}))
    return 0 if outcome.status == "completed" else 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so cleanup kills the run on SIGTERM
    raise SystemExit(main())
