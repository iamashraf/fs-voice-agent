"""tools/verify_live.py: the compose profiles are forced to fake plus kamailio, whatever .env says."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest


def test_verify_live_forces_the_fake_and_kamailio_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROFILES", "real")
    spec = importlib.util.spec_from_file_location(
        "verify_live", Path(__file__).resolve().parents[2] / "tools" / "verify_live.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    with patch("shutil.which", return_value="/bin/true"):  # no podman or docker needed to import
        spec.loader.exec_module(mod)
    assert mod.ENV["COMPOSE_PROFILES"] == "fake,kamailio"
