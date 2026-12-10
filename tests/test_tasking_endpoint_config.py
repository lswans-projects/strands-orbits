import ast
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from unittest.mock import Mock

from strands_orbits import Command, CommandResult, ConfigError, OrbitsConfig, SimulatedCommandService
from strands_orbits.tasking.api import SimulatedTaskingAPI, TaskingEndpointConfig, TaskingEndpointError

API_PATH = Path(__file__).resolve().parents[1] / "src" / "strands_orbits" / "tasking" / "api.py"
UNSPECIFIED = "0.0.0.0"  # noqa: S104
HOSTS = frozenset({"tasking.example"})


def _resolver(*addresses: str) -> Callable[[str], Sequence[str]]:
    def resolve(host: str) -> Sequence[str]:
        return list(addresses)

    return resolve


def _no_dns(host: str) -> Sequence[str]:
    raise AssertionError("resolver must not be called")


PUBLIC = _resolver("93.184.216.34")


def _endpoint(url: str = "https://tasking.example", **overrides: object) -> TaskingEndpointConfig:
    fields: dict[str, object] = {
        "url": url,
        "allowed_hosts": HOSTS,
        "region": "us-gov-west-1",
        "resolver": PUBLIC,
    }
    fields.update(overrides)
    return TaskingEndpointConfig(**fields)  # type: ignore[arg-type]


class TaskingEndpointConfigTests(unittest.TestCase):
    def test_rejects_non_https_and_credentials(self) -> None:
        for url in (
            "http://tasking.example",
            "https://user:pass@tasking.example",
            "https://user@tasking.example",
            "https://tasking.example/path?x=1",
            "https://tasking.example/path#frag",
            "https://tasking.example:8443",
            "https://tasking.example:notaport",
            "https://",
        ):
            with self.subTest(url=url), self.assertRaises(TaskingEndpointError):
                _endpoint(url, resolver=_no_dns)

    def test_default_port_allowed(self) -> None:
        self.assertEqual(_endpoint("https://tasking.example:443/v1").url, "https://tasking.example/v1")

    def test_rejects_unlisted_host(self) -> None:
        with self.assertRaises(TaskingEndpointError):
            _endpoint("https://other.example", resolver=_no_dns)
        with self.assertRaises(TaskingEndpointError):
            _endpoint(allowed_hosts=frozenset())

    def test_normalizes_host_and_allowlist(self) -> None:
        endpoint = _endpoint("https://Tasking.Example./v1", allowed_hosts=frozenset({"TASKING.example."}))
        self.assertEqual(endpoint.url, "https://tasking.example/v1")
        self.assertEqual(endpoint.allowed_hosts, frozenset({"tasking.example"}))

    def test_rejects_private_literal_and_private_dns(self) -> None:
        for literal in ("127.0.0.1", "[::1]", UNSPECIFIED, "10.1.2.3"):
            with self.subTest(literal=literal), self.assertRaises(TaskingEndpointError):
                host = literal.strip("[]")
                _endpoint(f"https://{literal}", allowed_hosts=frozenset({host}), resolver=_no_dns)
        for address in (
            "10.0.0.1",
            "169.254.1.1",
            "::1",
            "224.0.0.1",
            UNSPECIFIED,
            "100.64.0.1",
            "fd00::1",
            "::ffff:127.0.0.1",
            "fe80::1%eth0",
        ):
            with self.subTest(address=address), self.assertRaises(TaskingEndpointError):
                _endpoint(resolver=_resolver("93.184.216.34", address))
        for resolver in (_resolver(), _resolver("not-an-ip")):
            with self.subTest(resolver=resolver), self.assertRaises(TaskingEndpointError):
                _endpoint(resolver=resolver)

    def test_rejects_reserved_and_documentation_addresses(self) -> None:
        for address in (
            "240.0.0.1",
            "198.18.0.1",
            "192.0.0.8",
            "0.1.2.3",
            "192.0.2.5",
            "198.51.100.10",
            "203.0.113.7",
            "2002:a00:1::1",
            "2001:db8::1",
            "255.255.255.255",
        ):
            with self.subTest(address=address), self.assertRaises(TaskingEndpointError):
                _endpoint(resolver=_resolver(address))
        with self.assertRaises(TaskingEndpointError):
            _endpoint(resolver=_resolver("93.184.216.34", "240.0.0.1"))

    def test_endpoint_uses_shared_public_address_check(self) -> None:
        tree = ast.parse(API_PATH.read_text())
        functions = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        self.assertNotIn("_is_public", functions)
        module_names = {
            target.id
            for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        self.assertNotIn("_PRIVATE_NETWORKS", module_names)
        self.assertTrue(
            any(
                isinstance(node, ast.ImportFrom)
                and node.module == "network"
                and any(alias.name == "address_is_public" for alias in node.names)
                for node in tree.body
            )
        )

    def test_resolver_oserror_rejected(self) -> None:
        def broken(host: str) -> Sequence[str]:
            raise OSError("no dns")

        with self.assertRaises(TaskingEndpointError):
            _endpoint(resolver=broken)

    def test_accepts_public_allowlisted_endpoint(self) -> None:
        seen: list[str] = []

        def resolve(host: str) -> Sequence[str]:
            seen.append(host)
            return ["93.184.216.34"]

        endpoint = TaskingEndpointConfig(
            url="https://tasking.example",
            allowed_hosts=HOSTS,
            us_only=True,
            region="us-gov-west-1",
            resolver=resolve,
        )
        self.assertEqual(endpoint.url, "https://tasking.example")
        self.assertEqual(endpoint.region, "us-gov-west-1")
        self.assertEqual(seen, ["tasking.example"])

    def test_requires_us_region(self) -> None:
        for region in ("eu-west-1", "", "  "):
            with self.subTest(region=region), self.assertRaises(TaskingEndpointError):
                _endpoint(region=region)
        self.assertEqual(_endpoint(region="eu-west-1", us_only=False).region, "eu-west-1")

    def test_error_text_does_not_echo_url(self) -> None:
        with self.assertRaises(TaskingEndpointError) as caught:
            _endpoint("https://user:secret@tasking.example", resolver=_no_dns)
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("tasking.example", str(caught.exception))

    def test_config_requires_all_endpoint_settings(self) -> None:
        full = {
            "ORBITS_TASKING_ENDPOINT_URL": "https://tasking.example",
            "ORBITS_TASKING_ENDPOINT_REGION": "us-gov-west-1",
            "ORBITS_TASKING_ALLOWED_HOSTS": "Tasking.Example., backup.example, ., tasking.example",
        }
        for name in full:
            with self.subTest(only=name), self.assertRaises(ConfigError):
                OrbitsConfig.from_env({name: full[name]})
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({**full, "ORBITS_TASKING_ALLOWED_HOSTS": " , ."})
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({"ORBITS_TASKING_US_ONLY": "true"})
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({**full, "ORBITS_TASKING_ENDPOINT_REGION": "eu-west-1"})
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({**full, "ORBITS_TASKING_US_ONLY": "maybe"})

        defaults = OrbitsConfig.from_env({})
        self.assertEqual(defaults.tasking_endpoint_url, "")
        self.assertEqual(defaults.tasking_endpoint_region, "")
        self.assertEqual(defaults.tasking_allowed_hosts, ())
        self.assertTrue(defaults.tasking_us_only)

        config = OrbitsConfig.from_env(full, resolver=PUBLIC)
        self.assertEqual(config.tasking_endpoint_url, "https://tasking.example")
        self.assertEqual(config.tasking_endpoint_region, "us-gov-west-1")
        self.assertEqual(config.tasking_allowed_hosts, ("tasking.example", "backup.example"))
        self.assertTrue(config.tasking_us_only)
        self.assertEqual(config.ground_station_mode, "sim")
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({**full, "ORBITS_GROUND_STATION_MODE": "live"}, resolver=PUBLIC)

    def test_adapter_does_not_use_endpoint(self) -> None:
        service = Mock(spec=SimulatedCommandService)
        api = SimulatedTaskingAPI(service=service)
        command = Command(command_id="cmd-1", satellite_id="sat-1", kind="charge_sat")
        result = api.adapt(command, CommandResult(command_id="cmd-1", status="executed", reason="test", executed=True))
        self.assertEqual(result.status, "executed")
        self.assertEqual(service.mock_calls, [])
        self.assertFalse(any("endpoint" in name for name in vars(api)))

    def test_endpoint_module_imports_no_http_clients_or_aws(self) -> None:
        banned = {"requests", "httpx", "boto3", "botocore", "urllib3", "subprocess", "socket"}
        tree = ast.parse(API_PATH.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
        self.assertEqual(imported & banned, set())


if __name__ == "__main__":
    unittest.main()
