"""Outbound send → authenticated GOWS receipt → opaque bus event."""

import asyncio
from types import SimpleNamespace

import pytest

from ._loader import load_integration_module
from .test_application_poll_roundtrip import (
    LID,
    OTHER,
    PHONE,
    environment,
    send,
    webhook,
)
from .test_channel_services import _send, api

delivery = load_integration_module("delivery")


async def setup(monkeypatch):
    env = await environment(monkeypatch)
    env.entry.options["delivery_receipts_enabled"] = True
    runtime = env.entry.runtime_data
    runtime.session = await env.client.async_get_session()
    runtime.server = env.client.async_get_server.return_value = api.WahaServer(
        "2026.11.1", "GOWS", "CORE"
    )
    env.observer = runtime.outbound_observer
    env.receipts = env.observer.delivery_receipts = delivery.DeliveryReceipts(
        env.hass, env.entry, env.registry, runtime.session
    )
    env.client._request.return_value = {"id": f"true_{PHONE}_SYNTHETIC"}
    return env


def ack(code=2, *, peer=PHONE, token="SYNTHETIC", **fields):
    return {
        "event": "message.ack",
        "session": "default",
        "engine": "GOWS",
        "payload": {
            "id": f"true_{peer}_{token}",
            "from": peer,
            "fromMe": True,
            "to": None,
            "participant": None,
            "ack": code,
            "ackName": {
                -1: "ERROR",
                0: "PENDING",
                1: "SERVER",
                2: "DEVICE",
                3: "READ",
                4: "PLAYED",
            }.get(code, "UNKNOWN"),
            "_data": {"private": "DO_NOT_PUBLISH"},
            **fields,
        },
    }


def events(env):
    return [event for _, event in env.hass.bus.events]


async def test_delivery_is_separate_from_acceptance_and_monotonic(monkeypatch):
    env = await setup(monkeypatch)
    result = await _send(env, key="request_example")
    assert result["status"] == "accepted"
    assert result["message_id"].startswith("msg_")
    assert not events(env)
    for code in (0, 99, 1, 1, -1, 1, 2, -1, 3, 2, 4, 0):
        assert (await webhook(env, ack(code))).status == 200
    assert [event["status"] for event in events(env)] == [
        "server",
        "error",
        "delivered",
        "read",
    ]
    assert len({event["event_id"] for event in events(env)}) == 4
    for name, event in env.hass.bus.events:
        assert name == "waha_whatsapp_event"
        assert event == {
            "schema_version": 1,
            "type": "message.delivery",
            "config_entry_id": env.entry.entry_id,
            "conversation_id": env.direct,
            "conversation_type": "direct",
            "message": {"id": result["message_id"]},
            "status": event["status"],
            "event_id": event["event_id"],
            "occurred_at": event["occurred_at"],
            "client_request_id": "request_example",
        }
        assert event["event_id"].startswith("evt_")
        assert event["occurred_at"].endswith("+00:00")
        assert all(
            value not in str(event)
            for value in (PHONE, "SYNTHETIC", "DO_NOT_PUBLISH", "Rendered reply")
        )
    assert (await _send(env, key="request_example"))["replayed"]
    env.client._request.assert_awaited_once()
    assert len(events(env)) == 4


async def test_signed_receipt_rejects_misdirection_and_untracked_ids(monkeypatch):
    env = await setup(monkeypatch)
    await webhook(env, ack(3))
    await _send(env, key="demo")
    assert (await webhook(env, ack(), secret="wrong")).status == 401
    assert (await webhook(env, ack(), algorithm="sha1")).status == 401
    for invalid in (
        ack(peer=OTHER),
        ack(peer=LID),
        ack(token="OTHER"),
        ack(fromMe=False),
        ack(fromMe=1),
        ack(id=f"false_{PHONE}_SYNTHETIC"),
        ack(id=f"true_{OTHER}_SYNTHETIC"),
        ack(id=f"true_{PHONE}_SYNTHETIC_{OTHER}"),
        ack(to=OTHER),
        ack(participant=OTHER),
        ack(**{"from": OTHER}),
        ack(**{"from": None}),
        ack(peer="123456789@g.us"),
        ack(ackName="READ"),
        ack(True, ackName="SERVER"),
        ack(2.0),
        ack("2", ackName="DEVICE"),
        ack(ackName=[]),
        ack(id=[]),
        ack(ackName="UNKNOWN"),
        ack() | {"session": "other"},
        ack() | {"engine": "WEBJS"},
        ack() | {"me": {"id": OTHER}},
        ack() | {"payload": None},
        ack() | {"event": "message.ack.group"},
    ):
        assert (await webhook(env, invalid)).status == 200
        assert not events(env), invalid
    await webhook(env, ack(4))
    assert [e["status"] for e in events(env)] == ["read"]


@pytest.mark.parametrize(
    ("send_peer", "receipt_peer"),
    [(PHONE, LID), (LID, PHONE), (PHONE, PHONE.replace("@c.us", "@s.whatsapp.net"))],
)
async def test_current_verified_alias_required(monkeypatch, send_peer, receipt_peer):
    env = await setup(monkeypatch)
    env.client.async_resolve_lid.return_value = PHONE
    env.client._request.return_value = {"id": f"true_{send_peer}_SYNTHETIC"}
    sent = await _send(env, key="demo")
    await webhook(env, ack(peer=receipt_peer))
    assert events(env)[0]["message"]["id"] == sent["message_id"]
    env.entry.subentries.clear()
    await webhook(env, ack(3, peer=receipt_peer))
    assert len(events(env)) == 1


async def test_only_accepted_direct_sends_can_own_receipts(monkeypatch):
    env = await setup(monkeypatch)
    await env.registry.async_remember_message(f"true_{PHONE}_SYNTHETIC", env.direct)
    await webhook(env, ack())
    env.client._request.return_value = {}
    assert (await _send(env, key="no_id"))["message_id"] is None
    await webhook(env, ack())
    env.client._request.return_value = {"id": f"true_{OTHER}_SYNTHETIC"}
    await _send(env, key="wrong_address")
    await webhook(env, ack())
    assert not events(env)


async def test_early_ack_scoped_to_inflight_send_and_matching_message(monkeypatch):
    env = await setup(monkeypatch)

    async def provider(*_args, **_kwargs):
        await webhook(env, ack(3))
        await webhook(env, ack(2))
        await webhook(env, ack(3, token="FUTURE"))
        assert not events(env)
        return {"id": f"true_{PHONE}_SYNTHETIC"}

    env.client._request.side_effect = provider
    sent = await _send(env, key="early")
    assert [e["status"] for e in events(env)] == ["read"]
    assert events(env)[0]["message"]["id"] == sent["message_id"]
    env.client._request.side_effect = None
    env.client._request.return_value = {"id": f"true_{PHONE}_FUTURE"}
    await _send(env, key="later")
    assert len(events(env)) == 1


async def test_poll_receipt_is_not_a_vote_or_legacy_action(monkeypatch):
    env = await setup(monkeypatch)
    sent = await send(env)
    await webhook(env, ack(3, token="POLLONE"))
    assert len(events(env)) == 1
    assert events(env)[0]["message"]["id"] == sent["message_id"]
    assert events(env)[0]["type"] == "message.delivery"
    assert env.manager.pending_count == 1
    assert not env.manager.selections(env.direct, 0, 100)["events"]


async def test_unload_during_verified_mapping_fences_publication(monkeypatch):
    env = await setup(monkeypatch)
    await _send(env, key="demo")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def mapping(_lid):
        entered.set()
        await release.wait()
        return PHONE

    env.client.async_resolve_lid = mapping
    task = asyncio.create_task(webhook(env, ack(peer=LID)))
    await asyncio.wait_for(entered.wait(), 1)
    await env.observer.async_stop()
    release.set()
    await task
    assert not events(env)


async def test_two_entries_and_two_direct_recipients_do_not_cross(monkeypatch):
    first = await setup(monkeypatch)
    second = await setup(monkeypatch)
    second.entry.entry_id = "other_entry"
    second.entry.data["webhook_secret"] = "synthetic-other-key"
    second.manager._webhook_secret = "synthetic-other-key"
    second.registry._secret = b"synthetic-other-key"
    second.direct = second.registry._contact(
        second.entry.subentries["contact"]
    ).conversation_id
    sent = await _send(first, key="first")
    other = await _send(second, key="second")
    assert sent["message_id"] != other["message_id"]
    assert (await webhook(second, ack())).status == 401
    assert not events(second)
    await webhook(second, ack(), secret="synthetic-other-key")
    assert events(second)[0]["message"]["id"] == other["message_id"]
    assert not events(first)
    contact = SimpleNamespace(
        subentry_id="other",
        subentry_type="recipient",
        data={"recipient": OTHER.split("@")[0]},
    )
    first.entry.subentries["other"] = contact
    route = first.registry._contact(contact).conversation_id
    first.client._request.return_value = {"id": f"true_{OTHER}_SECOND"}
    other_sent = await _send(first, route=route, key="other")
    await webhook(first, ack(peer=OTHER))
    await webhook(first, ack(token="SECOND"))
    assert not events(first)
    await asyncio.gather(
        webhook(first, ack(peer=OTHER, token="SECOND")), webhook(first, ack(3))
    )
    assert {
        (e["conversation_id"], e["message"]["id"], e["status"]) for e in events(first)
    } == {
        (first.direct, sent["message_id"], "read"),
        (route, other_sent["message_id"], "delivered"),
    }


async def test_disconnect_and_runtime_replacement_forget_receipts(monkeypatch):
    env = await setup(monkeypatch)
    await _send(env, key="before")
    await webhook(
        env,
        {
            "event": "session.status",
            "session": "default",
            "payload": {"status": "STOPPED"},
        },
    )
    await webhook(env, ack())
    assert not events(env)
    await webhook(
        env,
        {
            "event": "session.status",
            "session": "default",
            "payload": {"status": "WORKING"},
        },
    )
    await webhook(env, ack())
    assert not events(env)
    env.client._request.return_value = {"id": f"true_{PHONE}_AFTER"}
    await _send(env, key="after")
    await webhook(env, ack(token="AFTER"))
    assert len(events(env)) == 1
    env.observer.delivery_receipts = delivery.DeliveryReceipts(
        env.hass, env.entry, env.registry, env.entry.runtime_data.session
    )
    await webhook(env, ack(3, token="AFTER"))
    assert len(events(env)) == 1


async def test_conflicting_lid_echo_cannot_authorize_delivery(monkeypatch):
    env = await setup(monkeypatch)
    await _send(env, key="example")
    del env.client.async_resolve_lid  # use the real API mapping parser
    env.client._request.return_value = {"lid": "166666666666666@lid", "pn": PHONE}
    await webhook(env, ack(peer=LID))
    assert not events(env)
    env.client._request.return_value = {"pn": PHONE}
    await webhook(env, ack(peer=LID))
    assert [event["status"] for event in events(env)] == ["delivered"]


async def test_discovery_recovers_missed_status_without_reviving_old_sends(monkeypatch):
    env = await setup(monkeypatch)
    session = env.entry.runtime_data.session
    call = SimpleNamespace(hass=env.hass, data={"config_entry_id": env.entry.entry_id})
    capabilities = env.handlers["_async_handle_get_channel_capabilities"]
    await _send(env, key="old")
    env.client.async_get_session.return_value = api.WahaSession(
        "default", "STOPPED", None, None
    )
    assert not (await capabilities(call))["delivery_receipts"]
    await webhook(env, ack())
    assert not events(env)
    env.client.async_get_session.return_value = session
    assert (await capabilities(call))["delivery_receipts"]
    await webhook(env, ack())
    assert not events(env)
    env.client._request.return_value = {"id": f"true_{PHONE}_NEW"}
    await _send(env, key="new")
    await webhook(env, ack(token="NEW"))
    assert [e["client_request_id"] for e in events(env)] == ["new"]
    env.client.async_get_session.return_value = api.WahaSession(
        "default", "WORKING", OTHER, None
    )
    assert not (await capabilities(call))["delivery_receipts"]
    await webhook(env, ack(3, token="NEW"))
    assert len(events(env)) == 1


async def test_unkeyed_redacted_send_uses_same_opaque_observation_id(monkeypatch):
    env = await setup(monkeypatch)
    env.entry.options["outbound_observations_enabled"] = True
    env.entry.subentries["contact"].data["observation_content_redacted"] = True
    sent = await _send(env)
    await webhook(env, ack())
    observation, receipt = events(env)
    assert observation["type"] == "message.outbound"
    assert observation["content_redacted"] is True
    assert receipt["type"] == "message.delivery"
    assert receipt["client_request_id"] is None
    assert (
        receipt["message"]["id"] == observation["message"]["id"] == sent["message_id"]
    )
    assert "Rendered reply" not in str(events(env))


@pytest.mark.parametrize("slow", [False, True])
async def test_poll_receipt_during_registration_survives_tracking_write(
    monkeypatch, slow
):
    """Deliver once during the first storage operation after optional tracking."""
    env = await setup(monkeypatch)
    first_write = asyncio.Event()
    release = asyncio.Event()
    saved = env.store.async_save
    save_poll = env.manager._store.async_save
    writes = 0
    delivered = False

    async def on_registration():
        nonlocal delivered
        if not delivered:
            delivered = True
            await webhook(env, ack(3, token="POLLONE"))

    async def save_message(data):
        nonlocal writes
        writes += 1
        if writes == 1 and slow:
            first_write.set()
            await release.wait()
        elif writes > 1:
            await on_registration()
        await saved(data)

    async def register(data):
        await on_registration()
        await save_poll(data)

    env.store.async_save = save_message
    env.manager._store.async_save = register
    if slow:
        # Force the observer deadline before the first disk write finishes.
        monkeypatch.setattr(
            load_integration_module("outbound"), "_OBSERVATION_TIMEOUT_SECONDS", 0
        )
    task = asyncio.create_task(send(env))
    if slow:
        await asyncio.wait_for(first_write.wait(), 1)
        assert not task.done()
        release.set()
    result = await asyncio.wait_for(task, 1)
    assert [event["status"] for event in events(env)] == ["read"]
    assert events(env)[0]["message"]["id"] == result["message_id"]
    assert writes == 1
    assert env.manager.pending_count == 1


async def test_poll_still_saves_mapping_if_observer_write_failed(monkeypatch):
    env = await setup(monkeypatch)
    save = env.store.async_save

    async def fail_once(data):
        env.store.async_save = save
        raise OSError("synthetic write failure")

    env.store.async_save = fail_once
    result = await send(env)
    assert (
        env.registry.resolve_message(result["message_id"], env.direct)
        == f"true_{PHONE}_POLLONE"
    )
    assert env.manager.pending_count == 1
    env.client._request.assert_awaited_once()
