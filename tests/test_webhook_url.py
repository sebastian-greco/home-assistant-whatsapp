"""Private callback routing with Home Assistant's real URL helpers."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("homeassistant")

from custom_components import waha_whatsapp as integration  # noqa: E402


@pytest.mark.parametrize(
    ("port", "use_ssl", "origin"),
    [
        (8123, False, "http://homeassistant:8123"),
        (80, False, "http://homeassistant"),
        (9123, False, "http://homeassistant:9123"),
        (443, True, "https://homeassistant"),
        (8443, True, "https://homeassistant:8443"),
    ],
)
def test_discovered_webhook_uses_core_listener(port, use_ssl, origin):
    hass = SimpleNamespace(
        config=SimpleNamespace(
            components={"hassio"},
            api=SimpleNamespace(port=port, use_ssl=use_ssl),
            external_url="https://proxy.example.org",
        )
    )
    entry = SimpleNamespace(data={integration.CONF_ADDON_SLUG: "test_waha"})
    assert integration._webhook_url(hass, entry, "private") == (
        f"{origin}/api/webhook/private"
    )


def test_missing_supervisor_url_does_not_fall_back_to_external():
    hass = SimpleNamespace(config=SimpleNamespace(api=None))
    entry = SimpleNamespace(data={integration.CONF_ADDON_SLUG: "test_waha"})
    with pytest.raises(integration.WahaResponseError, match="Supervisor URL"):
        integration._webhook_url(hass, entry, "private")


def test_manual_webhook_keeps_internal_url_selection(monkeypatch):
    hass = SimpleNamespace()
    generate = Mock(return_value="http://ha.lan:8090/api/webhook/private")
    monkeypatch.setattr(integration.webhook, "async_generate_url", generate)
    entry = SimpleNamespace(data={})
    assert integration._webhook_url(hass, entry, "private") == generate.return_value
    generate.assert_called_once_with(
        hass, "private", allow_external=False, prefer_external=False
    )
