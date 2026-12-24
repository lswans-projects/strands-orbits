"""Optional features and the install-time choice of which to turn on.

Nothing here creates a cloud resource, installs a package or calls AWS. It reads and writes one small
file of choices. Most paid features are off until the user turns them on; EC2 managed demodulation is
on by default and deploys during setup unless the user turns it off.
"""

from __future__ import annotations

import importlib.util
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import OrbitsError


class FeatureError(OrbitsError):
    """An unknown or unavailable feature."""


@dataclass(frozen=True)
class Feature:
    id: str
    title: str
    summary: str
    cost: str  # "free" or a plain note on what it can cost
    extra: str = ""  # pip extra that provides its packages
    module: str = ""  # a module that must import for the feature to work
    env: tuple[tuple[str, str], ...] = ()  # environment defaults set when it is on
    needs: tuple[str, ...] = ()  # other features it needs
    available: bool = True  # False = designed but not shipped yet
    always_on: bool = False
    default_on: bool = False  # on until the user says otherwise

    @property
    def paid(self) -> bool:
        return self.cost != "free"


FEATURES: tuple[Feature, ...] = (
    Feature(
        id="simulation",
        title="Simulation",
        summary="Simulated satellites, SGP4 passes and the Strands tools. Runs on your computer.",
        cost="free",
        always_on=True,
    ),
    Feature(
        id="basilisk",
        title="Basilisk simulator",
        summary="High-fidelity orbit physics (optional, large install).",
        cost="free",
        extra="basilisk",
        module="Basilisk",
        env=(("ORBITS_ENABLE_BASILISK", "true"),),
        default_on=True,
    ),
    Feature(
        id="aws",
        title="AWS access",
        summary="boto3 client code. Uses your own AWS credentials. Creates nothing by itself.",
        cost="free",
        extra="aws",
        module="boto3",
        default_on=True,
    ),
    Feature(
        id="ground_station",
        title="Live Ground Station tasking",
        summary="Plan and reserve real AWS Ground Station downlink contacts. Each reservation needs your "
        "typed approval code.",
        cost="AWS bills each reserved contact, plus any receiver and pipeline you run.",
        extra="aws",
        module="boto3",
        env=(("ORBITS_GS_LIVE", "true"),),
        needs=("aws",),
    ),
    Feature(
        id="managed_demod",
        title="EC2 managed demodulation",
        summary="Deploys the EC2 receiver that demodulates and records Ground Station contacts.",
        cost="EC2, Elastic IP, S3, Lambda and Ground Station charges while deployed.",
        extra="aws",
        module="boto3",
        env=(("ORBITS_GS_MANAGED_DEMOD", "true"),),
        needs=("aws",),
        default_on=True,
    ),
    Feature(
        id="greenlight",
        title="AWS Greenlight guard (preview)",
        summary="Reservations go through an AgentCore Gateway that blocks them without your authorization. "
        "You deploy the Gateway yourself (docs/greenlight-setup.md); until you do, the agent will not start.",
        cost="AgentCore Gateway, Lambda, DynamoDB and CloudWatch charges while deployed.",
        extra="aws",
        module="boto3",
        env=(("ORBITS_GREENLIGHT", "true"),),
        needs=("ground_station",),
    ),
)

_BY_ID = {feature.id: feature for feature in FEATURES}


def get(feature_id: str) -> Feature:
    try:
        return _BY_ID[feature_id]
    except KeyError:
        raise FeatureError(f"unknown feature {feature_id!r}; choose from: {', '.join(_BY_ID)}") from None


def config_path(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    explicit = source.get("ORBITS_CONFIG_DIR", "").strip()
    if not explicit and env is not None and "XDG_CONFIG_HOME" not in env:
        explicit = os.environ.get("ORBITS_CONFIG_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser() / "features.toml"
    base = source.get("XDG_CONFIG_HOME", "").strip() or os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(base or Path.home() / ".config") / "strands-orbits" / "features.toml"


def status_label(feature: Feature, enabled: set[str]) -> str:
    if not feature.available:
        return "planned"
    if feature.always_on:
        return "on (core)"
    return "on" if feature.id in enabled else "off"


def has_saved_choice(path: Path | None = None) -> bool:
    """True once the person has chosen (or skipped past) the feature wizard."""
    return (path or config_path()).is_file()


def default_enabled() -> set[str]:
    """Features on before the user chooses. Managed demod is the one paid default."""
    return {f.id for f in FEATURES if f.default_on and f.available}


def load_enabled(path: Path | None = None) -> set[str]:
    """The features that are on. No saved choice (or an unreadable file) means the free defaults."""
    path = path or config_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return default_enabled()
    listed = data.get("enabled", [])
    if not isinstance(listed, list):
        return default_enabled()
    return {item for item in listed if isinstance(item, str) and item in _BY_ID and _BY_ID[item].available}


def save_enabled(enabled: set[str], path: Path | None = None) -> Path:
    path = path or config_path()
    chosen = sorted(item for item in enabled if not get(item).always_on)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "# Written by `strands-orbits setup`. Edit with `strands-orbits setup`, or by hand.\n"
    body += "enabled = [" + ", ".join(f'"{item}"' for item in chosen) + "]\n"
    path.write_text(body, encoding="utf-8")
    return path


def missing_packages(feature: Feature, find: Callable[[str], object | None] = importlib.util.find_spec) -> bool:
    """True when the feature needs a module that is not installed."""
    return bool(feature.module) and find(feature.module) is None


def resolve(requested: set[str]) -> set[str]:
    """Add what each requested feature needs. Refuse a feature that is not shipped."""
    result: set[str] = set()
    pending = list(requested)
    while pending:
        item = pending.pop()
        feature = get(item)
        if not feature.available:
            raise FeatureError(f"{feature.id} is not available yet")
        if item not in result:
            result.add(item)
            pending.extend(feature.needs)
    return result


def dependents(feature_id: str, enabled: set[str]) -> list[str]:
    return sorted(item for item in enabled if feature_id in get(item).needs)


def install_hint(features: set[str]) -> str:
    extras = sorted({get(item).extra for item in features if get(item).extra and missing_packages(get(item))})
    return f"pip install 'strands-orbits[{','.join(extras)}]'" if extras else ""


def apply_environment(env: dict[str, str] | None = None, path: Path | None = None) -> set[str]:
    """Set the defaults of every enabled feature and the saved AWS settings. Variables already set always win."""
    target = os.environ if env is None else env
    enabled = load_enabled(path if path is not None else config_path(target))
    for item in enabled:
        for name, value in get(item).env:
            target.setdefault(name, value)
    from .awssetup import apply_environment as apply_aws

    apply_aws(target)
    return enabled
