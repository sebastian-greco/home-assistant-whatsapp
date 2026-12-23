"""Metadata checks for the experimental WAHA HAOS app."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
APP_DIR = ROOT / "waha"


def _config() -> dict:
    return yaml.safe_load((APP_DIR / "config.yaml").read_text())


def test_app_defaults_are_private() -> None:
    config = _config()

    assert config["ingress"] is True
    assert config.get("panel_admin", True) is True
    assert config["ports"]["3000/tcp"] is None
    assert config["options"]["api_key"] is None
    assert config["options"]["download_media"] is False


def test_app_image_and_upstream_are_version_pinned() -> None:
    config = _config()
    dockerfile = (APP_DIR / "Dockerfile").read_text()

    assert config["version"] == "0.2.6"
    assert config["image"] == "ghcr.io/sebastian-greco/ha-waha"
    assert dockerfile.splitlines()[0] == (
        "FROM devlikeapro/waha:gows-2026.11.1@sha256:"
        "c1a5ec9829927917cac14cd368d1bd15aa935b33e78db251494b20dba3302c21"
    )
    assert "ARG BUILD_VERSION=0.2.6" in dockerfile
    assert (
        "COPY --from=node:24.24.0-bookworm-slim@sha256:"
        "1e2a191da7ef812346099744c3eabe9206ad21fdde53e9c2f5d2eaa76aeb60e0 "
        "/usr/local/bin/node /usr/local/bin/node"
    ) in dockerfile
    assert "ENV NODE_VERSION=24.24.0" in dockerfile


def test_device_name_uses_supervisor_string_schema() -> None:
    """Length validation belongs in the runtime, not Supervisor's str schema."""
    config = _config()
    runtime = (APP_DIR / "run.mjs").read_text()

    assert config["schema"]["device_name"] == "str"
    assert "device_name must contain between 1 and 64 characters" in runtime


def test_app_discovers_the_companion_integration() -> None:
    """The app advertises its private internal API to Home Assistant."""
    config = _config()

    assert config["discovery"] == ["waha_whatsapp"]
    assert (APP_DIR / "discovery.mjs").is_file()
