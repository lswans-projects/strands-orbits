"""Keep every test away from the real user's saved feature choices and from the first-run prompt."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_user_config(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORBITS_CONFIG_DIR", str(tmp_path_factory.mktemp("orbits-config")))
    monkeypatch.setenv("ORBITS_NO_PROMPT", "1")
    monkeypatch.setenv("ORBITS_SKIP_MANAGED_DEMOD_DEPLOY", "1")
    for name in ("ORBITS_GS_LIVE", "ORBITS_GREENLIGHT", "ORBITS_ENABLE_BASILISK"):
        monkeypatch.delenv(name, raising=False)
