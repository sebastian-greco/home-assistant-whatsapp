"""Race, capacity and failure regressions for optional receipt tracking."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from .test_application_poll_roundtrip import LID, PHONE, webhook
from .test_channel_services import _send, api
from .test_delivery import ack, delivery, events, setup


def _status(status, account=None):
    envelope = {
        "event": "session.status",
        "session": "default",
        "payload": {"status": status},
    }
    if account is not None:
        envelope["me"] = {"id": account}
    return envelope


async def test_fresh_capability_read_binds_startup_and_fences_old_result(monkeypatch):
    env = await setup(monkeypatch)
    session = env.entry.runtime_data.session
    startup = replace(session, status="STARTING", account_id=None)
    receipts = env.observer.delivery_receipts = delivery.DeliveryReceipts(
        env.hass, env.entry, env.registry, startup
    )
    assert not receipts.available(startup, generation=receipts.generation)
    stale = receipts.generation
    await webhook(env, _status("STOPPED"))
    assert not receipts.available(session, generation=stale)
    await _send(env, key="offline")
    assert receipts.available(session, generation=receipts.generation)
    await webhook(env, ack())
    assert events(env) == []
    env.client._request.return_value = {"id": f"true_{PHONE}_ONLINE"}
    await _send(env, key="online")
    await webhook(env, ack(token="ONLINE"))
    assert [event["status"] for event in events(env)] == ["delivered"]


@pytest.mark.parametrize("source", ["callback", "capabilities"])
async def test_foreign_account_retires_correlations(monkeypatch, source):
    env = await setup(monkeypatch)
    await _send(env, key="before")
    session = env.entry.runtime_data.session
    if source == "callback":
        await webhook(env, _status("WORKING", "15555555555@c.us"))
    else:
        foreign = replace(session, account_id="15555555555@c.us")
        assert not env.receipts.available(foreign, generation=env.receipts.generation)
        assert not env.receipts.available(session, generation=env.receipts.generation)
    # Optional me metadata is absent. Previously admitted sends stay fenced.
    await webhook(env, ack())
    assert events(env) == []


async def test_delayed_alias_cannot_attach_to_later_attempt(monkeypatch):
    env = await setup(monkeypatch)
    began = asyncio.Event()
    release_old = asyncio.Event()
    mapped = asyncio.Event()
    release_mapping = asyncio.Event()

    async def lookup(_lid):
        mapped.set()
        await release_mapping.wait()
        return PHONE

    env.client.async_resolve_lid = lookup

    async def provider(*_args, **_kwargs):
        began.set()
        await release_old.wait()
        return {"id": f"true_{PHONE}_OTHER"}

    env.client._request.side_effect = provider
    old = asyncio.create_task(_send(env, key="old"))
    await asyncio.wait_for(began.wait(), 1)
    callback = asyncio.create_task(webhook(env, ack(3, peer=LID)))
    await asyncio.wait_for(mapped.wait(), 1)
    env.client._request.side_effect = None
    await _send(env, key="later")
    release_mapping.set()
    await callback
    release_old.set()
    await old
    assert events(env) == []
    await webhook(env, ack())
    assert [event["status"] for event in events(env)] == ["delivered"]


async def test_attempt_correlation_and_early_ack_limits(monkeypatch):
    monkeypatch.setattr(delivery, "MAX_TRACKED_MESSAGES", 1)
    monkeypatch.setattr(delivery, "MAX_PENDING_SENDS", 1)
    monkeypatch.setattr(delivery, "MAX_EARLY_ACKS", 1)
    env = await setup(monkeypatch)
    retained = env.receipts.begin(env.direct, "direct", None)
    assert retained is not None
    assert env.receipts.begin(env.direct, "direct", None) is None
    env.receipts.abandon_untracked(retained)
    assert not env.receipts._pending

    async def provider(*_args, **_kwargs):
        await webhook(env, ack(token="UNMATCHED"))
        await webhook(env, ack(3))
        return {"id": f"true_{PHONE}_SYNTHETIC"}

    env.client._request.side_effect = provider
    await _send(env, key="first")
    assert events(env) == []
    env.client._request.side_effect = None
    env.client._request.return_value = {"id": f"true_{PHONE}_SECOND"}
    await _send(env, key="second")
    await webhook(env, ack())
    assert events(env) == []
    await webhook(env, ack(token="SECOND"))
    assert [event["status"] for event in events(env)] == ["delivered"]


async def test_missing_private_tracking_never_publishes_early_receipt(monkeypatch):
    env = await setup(monkeypatch)
    env.store.fail = True

    async def provider(*_args, **_kwargs):
        await webhook(env, ack(3))
        return {"id": f"true_{PHONE}_SYNTHETIC"}

    env.client._request.side_effect = provider
    result = await _send(env, key="demo")
    assert result["status"] == "accepted"
    assert result["message_id"] is None
    await webhook(env, ack())
    assert events(env) == []


async def test_optional_bus_failure_allows_stronger_update(monkeypatch):
    env = await setup(monkeypatch)
    await _send(env, key="demo")
    publish = env.hass.bus.async_fire

    def broken(*_args, **_kwargs):
        raise RuntimeError("private synthetic error")

    env.hass.bus.async_fire = broken
    assert (await webhook(env, ack())).status == 200
    env.hass.bus.async_fire = publish
    await webhook(env, ack())
    await webhook(env, ack(1))
    await webhook(env, ack(3))
    assert [event["status"] for event in events(env)] == ["read"]


@pytest.mark.parametrize(
    "status", ["PASSKEY_REQUIRED", "PASSKEY_CONFIRMATION_REQUIRED"]
)
async def test_pairing_retires_old_receipts(monkeypatch, status):
    env = await setup(monkeypatch)
    await _send(env, key="before")
    await webhook(env, _status(status))
    await webhook(env, ack())
    assert events(env) == []


@pytest.mark.parametrize("source", ["callback", "discovery"])
@pytest.mark.parametrize("missing", [True, False])
async def test_session_absence_retires_sends_but_network_failure_does_not(
    monkeypatch, source, missing
):
    env = await setup(monkeypatch)
    await _send(env, key="before")
    error = api.WahaSessionNotFoundError if missing else api.WahaConnectionError
    env.client.async_get_session.side_effect = error("synthetic")
    if source == "callback":
        await webhook(env, _status("WORKING"))
    else:
        call = SimpleNamespace(
            hass=env.hass, data={"config_entry_id": env.entry.entry_id}
        )
        result = await env.handlers["_async_handle_get_channel_capabilities"](call)
        assert not result["delivery_receipts"]
    await webhook(env, ack())
    assert len(events(env)) == int(not missing)


@pytest.mark.parametrize("already_stopped", [False, True])
async def test_delayed_missing_session_cannot_retire_reconnected_sends(
    monkeypatch, already_stopped
):
    env = await setup(monkeypatch)
    pending = asyncio.Event()
    release = asyncio.Event()

    async def delayed():
        pending.set()
        await release.wait()
        raise api.WahaSessionNotFoundError("synthetic")

    if already_stopped:
        await webhook(env, _status("STOPPED"))
    env.client.async_get_session.side_effect = delayed
    refresh = asyncio.create_task(webhook(env, _status("WORKING")))
    await asyncio.wait_for(pending.wait(), 1)
    if not already_stopped:
        await webhook(env, _status("STOPPED"))
    env.client.async_get_session.side_effect = None
    await webhook(env, _status("WORKING"))
    await _send(env, key="after")
    release.set()
    await refresh
    await webhook(env, ack())
    assert [event["status"] for event in events(env)] == ["delivered"]
