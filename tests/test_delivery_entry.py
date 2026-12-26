"""Real HA service registration, WAHA subscription and signed callback in a temp HA."""

import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from .test_api import FakeResponse, FakeSession

pytest.importorskip("homeassistant")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components import waha_whatsapp as integration  # noqa: E402
from custom_components.waha_whatsapp import channel_registry, config_flow  # noqa: E402


@pytest.mark.parametrize(
    ("enabled", "engine", "version", "supported"),
    [
        (True, "GOWS", "2026.11.1+haos", True),
        (False, "GOWS", "2026.11.1", False),
        (True, "GOWS", "2026.9.1", False),
        (True, "WEBJS", "2026.11.1", False),
    ],
)
async def test_delivery_entry(
    tmp_path, monkeypatch, enabled, engine, version, supported
):
    hass = HomeAssistant(str(tmp_path))
    account = "18888888888@c.us"
    peer = "19999999999@c.us"
    key = "synthetic-signing-key"
    entry = SimpleNamespace(
        title="Synthetic",
        entry_id="test_entry",
        domain=integration.DOMAIN,
        state=ConfigEntryState.LOADED,
        options={"delivery_receipts_enabled": enabled},
        data={
            "api_url": "http://example.invalid",
            "api_key": "synthetic",
            "session": "example",
            "webhook_id": "test_hook",
            "webhook_secret": key,
        },
        subentries={
            "contact": SimpleNamespace(
                subentry_id="contact",
                subentry_type="recipient",
                data={"recipient": peer.split("@")[0]},
            )
        },
        async_on_unload=Mock(),
        add_update_listener=Mock(),
    )
    server = FakeResponse(200, {"version": version, "engine": engine})
    session = FakeResponse(
        200, [{"name": "example", "status": "WORKING", "me": {"id": account}}]
    )
    http = FakeSession(
        server,
        session,
        FakeResponse(200, {"config": {}}),
        FakeResponse(200, {}),
        server,
        session,
        server,
        session,
        FakeResponse(200, {"id": f"true_{peer}_DEMO"}),
    )
    monkeypatch.setattr(integration, "async_get_clientsession", lambda _: http)
    monkeypatch.setattr(integration, "register_media_views", lambda _: None)
    monkeypatch.setattr(
        integration, "_webhook_url", lambda *_: "http://example.invalid/hook"
    )
    register = Mock()
    monkeypatch.setattr(integration.webhook, "async_register", register)
    monkeypatch.setattr(channel_registry, "_notify_entity_id", lambda *_: None)
    hass.config_entries = SimpleNamespace(
        async_get_entry=lambda _: entry,
        async_entries=lambda _: [entry],
        async_forward_entry_setups=AsyncMock(),
        async_unload_platforms=AsyncMock(return_value=True),
    )
    assert await integration.async_setup(hass, {})
    assert await integration.async_setup_entry(hass, entry)
    hook = http.requests[3]["json"]["config"]["webhooks"][0]
    assert ("message.ack" in hook["events"]) is supported
    assert "message.ack.group" not in hook["events"]
    assert register.call_args.kwargs["local_only"] is True
    assert hook["hmac"]["key"] == key
    caps = await hass.services.async_call(
        integration.DOMAIN,
        "get_channel_capabilities",
        {"config_entry_id": entry.entry_id},
        blocking=True,
        return_response=True,
    )
    assert caps["delivery_receipts"] is supported
    assert caps["outbound_observations"] is False
    events = []
    hass.bus.async_listen(
        "waha_whatsapp_event", lambda event: events.append(event.data)
    )
    contact = await entry.runtime_data.channel_registry.async_resolve_chat(peer)
    result = await hass.services.async_call(
        integration.DOMAIN,
        "send_to_conversation",
        {
            "conversation_id": contact.conversation_id,
            "message": "Synthetic text",
            "client_request_id": "demo",
        },
        blocking=True,
        return_response=True,
    )
    assert result["status"] == "accepted"
    assert result["message_id"].startswith("msg_")
    raw = json.dumps(
        {
            "event": "message.ack",
            "session": "example",
            "engine": engine,
            "me": {"id": account},
            "payload": {
                "id": f"true_{peer}_DEMO",
                "from": peer,
                "fromMe": True,
                "participant": None,
                "to": None,
                "ack": 2,
                "ackName": "DEVICE",
            },
        }
    ).encode()
    request = SimpleNamespace(
        content=SimpleNamespace(read=AsyncMock(return_value=raw)),
        headers={
            "X-Webhook-Hmac-Algorithm": "sha512",
            "X-Webhook-Hmac": hmac.new(key.encode(), raw, hashlib.sha512).hexdigest(),
        },
    )
    callback = register.call_args.args[4]
    assert (await callback(hass, "test_hook", request)).status == 200
    await hass.async_block_till_done()
    assert len(events) == int(supported)
    if supported:
        assert events[0]["status"] == "delivered"
        assert events[0]["message"] == {"id": result["message_id"]}
    assert await integration.async_unload_entry(hass, entry)


async def test_delivery_options_are_separate_and_default_off(monkeypatch):
    preview = config_flow.GuestAdminPreview(contacts=(), gaps=())
    schema = config_flow._guest_group_options_schema(preview, {})
    assert schema({})["delivery_receipts_enabled"] is False
    monkeypatch.setattr(
        config_flow, "async_guest_admin_preview", AsyncMock(return_value=preview)
    )
    flow = SimpleNamespace(
        hass=None,
        config_entry=SimpleNamespace(options={}),
        async_create_entry=lambda **fields: fields,
    )
    result = await config_flow.WahaWhatsAppOptionsFlow.async_step_init(
        flow, schema({"delivery_receipts_enabled": True})
    )
    assert result["data"]["delivery_receipts_enabled"] is True
    assert result["data"]["outbound_observations_enabled"] is False
    assert result["data"]["guest_group_enabled"] is False
