"""Managed group recovery using the real manager, store and webhook parser."""

import asyncio
import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import timedelta
from functools import partial
from itertools import count
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ._loader import INTEGRATION_PATH, load_integration_module
from .test_channel_services import _functions, _handlers, polls
from .test_guest_manager import BOT, GROUP, GUEST, make_manager

api = load_integration_module("api")
recovery = load_integration_module("guest_recovery")
webhook = load_integration_module("guest_webhook")


class Timer:
    """Hold only one pending timer, without sleeping or driving the system clock."""

    def __init__(self):
        self.callback = None
        self.delays = []

    def schedule(self, seconds, callback):
        assert self.callback is None
        self.delays.append(seconds)
        self.callback = callback
        return self.cancel

    def cancel(self):
        self.callback = None

    async def fire(self):
        callback, self.callback = self.callback, None
        assert callback is not None
        await callback(None)


def change(kind="join", *, user=GUEST, event_id="join-1"):
    return {
        "event": "group.v2.participants",
        "session": "house",
        "id": event_id,
        "payload": {
            "group": {"id": GROUP},
            "type": kind,
            "timestamp": webhook.time.time(),
            "participants": [
                {"id": user, "role": "left" if kind == "leave" else "participant"}
            ],
        },
    }


def add_guest(client, guest=GUEST, *, pn=None):
    client.roster.append(SimpleNamespace(id=guest, pn=pn, role="participant"))


@pytest.fixture
async def env(monkeypatch):
    # Pin the order of callbacks and roster reads even on a coarse host clock.
    # Tests that exercise equal timestamps set them explicitly.
    ticks = count(1_800_000_000_001)
    clock = SimpleNamespace(time=lambda: next(ticks) / 1000, monotonic=monotonic)
    for name in ("guest_manager", "guest_registry", "guest_webhook"):
        monkeypatch.setattr(load_integration_module(name), "time", clock)
    timer = Timer()
    manager, client, store, events = make_manager(schedule=timer.schedule)
    client.async_refresh_groups = AsyncMock()
    assert (await manager.async_setup())["ready"]
    events.clear()
    client.writes.clear()
    return SimpleNamespace(
        timer=timer, manager=manager, client=client, events=events, store=store
    )


async def test_delayed_roster_retries_once_without_refresh(env):
    callback = change()
    assert await env.manager.async_handle_webhook(callback)
    assert await env.manager.async_handle_webhook(callback)
    assert not env.events
    assert env.timer.delays == [2]
    add_guest(env.client)
    await env.timer.fire()
    assert await env.manager.async_handle_webhook(callback)
    [event] = env.events
    assert event["type"] == "group.participant.joined"
    assert event["source"] == "reconciliation"
    assert event["occurred_at"] is None
    assert event["membership"]["membership_id"] in env.store.data["memberships"]
    assert env.timer.callback is None
    env.client.async_refresh_groups.assert_not_awaited()


async def test_refresh_rechecks_before_emitting_and_coalesces_two_joins(env):
    other = "1234567@c.us"
    await env.manager.async_handle_webhook(change())
    await env.manager.async_handle_webhook(change(user=other, event_id="join-2"))

    def refresh():
        assert not env.events
        add_guest(env.client, "1234@lid", pn=GUEST)
        add_guest(env.client, other)

    env.client.async_refresh_groups.side_effect = refresh
    await env.timer.fire()
    assert env.timer.delays == [2]
    assert not env.manager.recovery.pending
    assert [event["type"] for event in env.events] == ["group.participant.joined"] * 2
    assert env.client.writes == []
    env.client.async_refresh_groups.assert_awaited_once_with()


async def test_stale_leave_suspends_routes_and_uses_verified_alias(env):
    add_guest(env.client, "1234@lid", pn=GUEST)
    await env.manager.async_reconcile(force=True)
    old_route = env.events[0]["membership"]["direct_conversation_id"]
    env.client.roster[-1].pn = None
    await env.manager.async_handle_webhook(change("leave"))
    assert not env.manager.snapshot()["ready"]
    assert env.manager.registry.resolve_route(old_route) is None
    assert not (await env.manager.async_reconcile(force=True))["ready"]
    env.client.async_refresh_groups.side_effect = lambda: env.client.roster.pop()
    await env.timer.fire()
    assert env.manager.snapshot()["ready"]
    assert env.manager.registry.resolve_route(old_route) is None
    assert [event["type"] for event in env.events] == [
        "group.participant.joined",
        "group.participant.left",
    ]
    assert env.timer.callback is None


@pytest.mark.parametrize("failed", [True, False])
async def test_backoff_bounded_redacted_and_periodic_read_can_recover(
    env, caplog, failed
):
    if failed:
        env.client.async_refresh_groups.side_effect = api.WahaRequestError(GUEST, 429)
    callback = change()
    await env.manager.async_handle_webhook(callback)
    for _ in range(5):
        await env.timer.fire()
        await env.manager.async_handle_webhook(callback)
    assert not env.events
    assert env.timer.delays == [2, 5, 15, 45, 120]
    assert env.timer.callback is None
    env.client.async_refresh_groups.assert_awaited_once_with()
    stats = env.manager.recovery.diagnostics
    assert stats["refresh_attempts"] == 1
    assert stats["refresh_failures"] == int(failed)
    assert stats["exhausted"] == 1
    assert "still unconfirmed" in caplog.text
    for private in (GUEST, GROUP, callback["id"]):
        assert private not in str(stats) + caplog.text
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    assert len(env.events) == 1
    assert not env.manager.recovery.pending


async def test_resolved_before_timer_and_stale_callback_after_unload(env):
    await env.manager.async_handle_webhook(change())
    stale = env.timer.callback
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    assert env.timer.callback is None
    await env.manager.async_handle_webhook(change("leave", event_id="left"))
    current = env.timer.callback
    await stale(None)
    assert env.timer.callback is current
    await env.manager.async_stop()
    assert env.timer.callback is None
    await current(None)
    assert not await env.manager.async_handle_webhook(change())
    env.client.async_refresh_groups.assert_not_awaited()


async def test_stop_drains_inflight_refresh_without_publishing_or_rearming(env):
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked():
        started.set()
        await release.wait()
        add_guest(env.client)

    env.client.async_refresh_groups.side_effect = blocked
    await env.manager.async_handle_webhook(change())
    running = asyncio.create_task(env.timer.fire())
    await started.wait()
    stopping = asyncio.create_task(env.manager.async_stop())
    await asyncio.sleep(0)
    assert not stopping.done()
    release.set()
    await asyncio.gather(stopping, running)
    assert not env.events
    assert env.timer.callback is None
    assert not env.manager.snapshot()["ready"]


async def test_refresh_does_not_bypass_account_or_security_verification(env):
    await env.manager.async_handle_webhook(change())
    env.client.session.account_id = "123@c.us"
    await env.timer.fire()
    env.client.async_refresh_groups.assert_not_awaited()
    env.client.session.account_id = BOT

    def refresh():
        add_guest(env.client)
        env.client.security["members_can_add"] = True

    env.client.async_refresh_groups.side_effect = refresh
    await env.timer.fire()
    assert not env.events
    assert not env.manager.snapshot()["ready"]
    assert env.timer.delays == [2, 5, 15]
    env.client.security["members_can_add"] = False
    await env.timer.fire()
    assert len(env.events) == 1
    assert env.timer.callback is None


async def test_join_requests_wrong_session_and_wrong_group_do_not_arm_retries(env):
    wrong_session, wrong_group, request = change(), change(), change()
    wrong_session["session"] = "other"
    wrong_group["payload"]["group"]["id"] = "12345@g.us"
    request["event"] += ".join-request"
    for callback in (wrong_session, wrong_group, request):
        assert not await env.manager.async_handle_webhook(callback)
    assert env.timer.delays == []
    assert not env.manager.recovery.pending


@pytest.mark.parametrize(
    ("valid", "enabled", "session", "status", "expected"),
    [
        (True, True, "house", "WORKING", True),
        (True, True, "other", "WORKING", False),
        (False, True, "house", "WORKING", False),
        (True, False, "house", "WORKING", False),
        (True, True, "house", "STARTING", False),
    ],
)
async def test_signed_reconnect_checks_roster_and_preserves_activity(
    env, valid, enabled, session, status, expected
):
    parser = _functions(
        INTEGRATION_PATH / "poll_manager.py",
        {"verify_signature", "decode_payload"},
        {
            "verify_hmac_sha512": polls.verify_hmac_sha512,
            "json": json,
            "Mapping": Mapping,
        },
        methods=True,
    )
    poll = SimpleNamespace(
        verify_signature=partial(
            parser["verify_signature"], SimpleNamespace(_webhook_secret="key")
        ),
        decode_payload=parser["decode_payload"],
    )
    add_guest(env.client)
    envelope = {
        "event": "session.status",
        "session": session,
        "payload": {"status": status},
    }
    body = json.dumps(envelope).encode()
    signature = hmac.new(b"key", body, hashlib.sha512).hexdigest()
    request = SimpleNamespace(
        headers={
            "X-Webhook-Hmac-Algorithm": "sha512",
            "X-Webhook-Hmac": signature if valid else "invalid",
        },
        content=SimpleNamespace(read=AsyncMock(return_value=body)),
    )
    activity = AsyncMock()
    inbound = Mock()
    response = await _handlers()["_async_handle_waha_webhook"](
        poll,
        None,
        env.manager,
        inbound,
        enabled,
        None,
        "wh",
        request,
        activity_manager=activity,
    )
    assert response.status == (200 if valid else 401)
    assert activity.async_handle_session_status.await_count == int(valid)
    assert len(env.events) == int(expected)
    if expected:
        inbound.update_verified_bot_jid.assert_called_once_with(BOT)
        assert env.events[0]["source"] == "reconciliation"
    else:
        inbound.update_verified_bot_jid.assert_not_called()
    env.client.async_refresh_groups.assert_not_awaited()


async def test_old_join_does_not_cancel_a_newer_leave_or_restore_guest_routes(env):
    add_guest(env.client, "1234@lid", pn=GUEST)
    old_join = change(user="1234@lid")
    await env.manager.async_reconcile(force=True)
    await env.manager.async_handle_webhook(change("leave", event_id="leave-1"))
    await env.manager.async_handle_webhook(old_join)
    assert not env.manager.snapshot()["ready"]
    assert env.timer.delays == [2]
    await env.manager.async_handle_webhook(change(user="1234@lid", event_id="rejoin"))
    assert env.timer.callback is None
    assert env.manager.snapshot()["ready"]
    assert len(env.events) == 1


async def test_independent_change_during_cooldown_can_refresh_after_it(
    env, monkeypatch
):
    now = 1000
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: now))
    env.client.async_refresh_groups.side_effect = lambda: add_guest(env.client)
    await env.manager.async_handle_webhook(change())
    await env.timer.fire()
    assert env.client.async_refresh_groups.await_count == 1
    other = "1234567@c.us"
    await env.manager.async_handle_webhook(change(user=other, event_id="join-2"))
    await env.timer.fire()
    assert env.client.async_refresh_groups.await_count == 1
    env.client.async_refresh_groups.side_effect = lambda: add_guest(env.client, other)
    now += recovery.REFRESH_COOLDOWN
    await env.timer.fire()
    assert env.client.async_refresh_groups.await_count == 2
    assert env.timer.callback is None
    assert len(env.events) == 2


async def test_fallback_is_read_only_and_registered_for_thirty_minutes(env):
    track = Mock()
    setup = _functions(
        INTEGRATION_PATH / "__init__.py",
        {"_track_guest_recovery"},
        {
            "timedelta": timedelta,
            "async_track_time_interval": track,
            "EVENT_HOMEASSISTANT_STOP": "stop",
        },
    )
    hass, entry = Mock(), Mock()
    entry.runtime_data.guest_manager = env.manager
    entry.runtime_data.guest_registry = env.manager.registry
    setup["_track_guest_recovery"](hass, entry)
    _, check, interval = track.call_args.args
    assert interval == timedelta(minutes=30)
    entry.async_on_unload.assert_called_with(track.return_value)
    add_guest(env.client)
    await check(None)
    await check(None)
    [event] = env.events
    assert event["source"] == "reconciliation"
    env.client.async_refresh_groups.assert_not_awaited()
    assert env.client.writes == []


async def test_two_callbacks_predating_first_read_recover_independently(env):
    other = "1234567@c.us"
    first = change()
    second = change(user=other, event_id="join-2")
    await env.manager.async_handle_webhook(first)
    add_guest(env.client)
    await env.manager.async_handle_webhook(second)
    assert len(env.events) == 1
    assert env.manager.recovery.diagnostics["pending_participants"] == 1
    add_guest(env.client, other)
    await env.timer.fire()
    assert len(env.events) == 2
    assert not env.manager.recovery.pending
    env.client.async_refresh_groups.assert_not_awaited()


async def test_leave_in_same_burst_as_join_keeps_old_route_suspended(env):
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    old_route = env.events[0]["membership"]["direct_conversation_id"]
    other = "1234567@c.us"
    joined = change(user=other)
    left = change("leave", event_id="left")
    add_guest(env.client, other)
    await env.manager.async_handle_webhook(joined)
    await env.manager.async_handle_webhook(left)
    assert not env.manager.snapshot()["ready"]
    assert env.manager.registry.resolve_route(old_route) is None
    assert not await env.manager.async_verify_guest_destination(GUEST)
    assert env.timer.delays == [2]
    env.client.roster = [row for row in env.client.roster if row.id != GUEST]
    await env.timer.fire()
    assert env.manager.snapshot()["ready"]
    assert env.events[-1]["type"] == "group.participant.left"


async def test_leave_tracks_alias_first_learned_after_callback(env):
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    guest = env.client.roster[-1]
    guest.id, guest.pn = "1234@lid", GUEST
    await env.manager.async_handle_webhook(change("leave"))
    guest.pn = None
    await env.timer.fire()
    env.client.async_refresh_groups.assert_awaited_once_with()
    assert not env.manager.snapshot()["ready"]
    assert env.manager.recovery.uncertain_departure
    assert env.timer.delays == [2, 5]
    env.client.roster.remove(guest)
    await env.timer.fire()
    assert env.manager.snapshot()["ready"]
    assert env.events[-1]["type"] == "group.participant.left"


async def test_whole_second_leave_wins_over_tied_join_and_later_role_change(env):
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    observed = env.manager.snapshot()["observed_at"]
    left = change("leave", event_id="left")
    left["payload"]["timestamp"] = int(observed)
    await env.manager.async_handle_webhook(left)
    assert not env.manager.snapshot()["ready"]
    tied = change()
    tied["payload"]["timestamp"] = int(observed)
    await env.manager.async_handle_webhook(tied)
    await env.manager.async_handle_webhook(change("demote", event_id="demotion"))
    assert not env.manager.snapshot()["ready"]
    assert env.timer.delays == [2]
    env.client.roster.pop()
    await env.timer.fire()
    assert env.events[-1]["type"] == "group.participant.left"
    assert env.manager.snapshot()["ready"]


async def test_future_timestamp_does_not_suspend_a_verified_roster(env):
    callback = change()
    callback["payload"]["timestamp"] += 30
    add_guest(env.client)
    await env.manager.async_handle_webhook(callback)
    assert env.manager.snapshot()["ready"]
    assert env.events[0]["source"] == "reconciliation"
    assert env.events[0]["occurred_at"] is None


async def test_full_join_queue_prioritizes_a_real_departure(env):
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    old_route = env.events[0]["membership"]["direct_conversation_id"]
    many = change()
    many["payload"]["participants"] = [
        {"id": f"{i + 1}@c.us", "role": "participant"}
        for i in range(recovery.MAX_CHANGED_PARTICIPANTS)
    ]
    await env.manager.async_handle_webhook(many)
    await env.manager.async_handle_webhook(change("leave", event_id="left"))
    assert not env.manager.snapshot()["ready"]
    assert env.manager.registry.resolve_route(old_route) is None
    assert env.manager.recovery.uncertain_departure
    assert not env.manager.recovery.departure_overflow
    env.client.roster.pop()
    await env.timer.fire()
    assert env.manager.snapshot()["ready"]
    assert env.events[-1]["type"] == "group.participant.left"


async def test_overflow_of_departures_keeps_routing_off_until_reload(env, monkeypatch):
    monkeypatch.setattr(recovery, "MAX_CHANGED_PARTICIPANTS", 1)
    other = "1234567@c.us"
    add_guest(env.client)
    add_guest(env.client, other)
    await env.manager.async_reconcile(force=True)
    await env.manager.async_handle_webhook(change("leave", event_id="left-1"))
    await env.manager.async_handle_webhook(
        change("leave", event_id="left-2", user=other)
    )
    assert env.manager.recovery.diagnostics["departure_overflow"]
    env.client.roster.pop()
    env.client.roster.pop()
    await env.timer.fire()
    assert not env.manager.snapshot()["ready"]
    assert env.manager.failure_reason == "guest_departure_overflow"
    assert not (await env.manager.async_reconcile(force=True))["ready"]
    await env.manager.async_stop()
    resumed, _, _, _ = make_manager(env.client, env.store)
    assert (await resumed.async_setup())["ready"]
    assert env.client.writes == []


async def test_second_leave_fences_a_delayed_intervening_join(env):
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    old_route = env.events[0]["membership"]["direct_conversation_id"]
    left = change("leave", event_id="left-1")
    joined = change("join", event_id="joined")
    left_again = change("leave", event_id="left-2")
    for event in (left, left_again, joined):
        await env.manager.async_handle_webhook(event)
    assert env.manager.recovery.uncertain_departure
    assert not env.manager.snapshot()["ready"]
    assert env.manager.registry.resolve_route(old_route) is None
    assert not await env.manager.async_verify_guest_destination(GUEST)
    env.client.roster.pop()
    await env.timer.fire()
    assert env.events[-1]["type"] == "group.participant.left"
    assert env.manager.snapshot()["ready"]


async def test_newer_matching_join_fences_old_leave_across_verified_aliases(env):
    add_guest(env.client, "1234@lid", pn=GUEST)
    await env.manager.async_reconcile(force=True)
    left = change("leave", event_id="left")
    joined = change("join", user="1234@lid", event_id="returned")
    await env.manager.async_handle_webhook(joined)
    await env.manager.async_handle_webhook(left)
    assert not env.manager.recovery.pending
    assert env.timer.callback is None
    assert env.manager.snapshot()["ready"]
    assert len(env.events) == 1


async def test_future_join_cannot_cancel_departure_recovery(env):
    add_guest(env.client)
    await env.manager.async_reconcile(force=True)
    await env.manager.async_handle_webhook(change("leave", event_id="left"))
    future = change()
    future["payload"]["timestamp"] += 30
    await env.manager.async_handle_webhook(future)
    assert env.manager.recovery.uncertain_departure
    assert not env.manager.snapshot()["ready"]
