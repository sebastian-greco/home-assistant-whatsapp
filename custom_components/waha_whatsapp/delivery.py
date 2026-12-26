"""Authenticated best-effort delivery evidence for locally submitted messages."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .api import WahaMessage, WahaSession, WahaSessionNotFoundError
from .channel_registry import MAX_TRACKED_MESSAGES, MESSAGE_TTL_SECONDS, ChannelRegistry
from .const import CONF_DELIVERY_RECEIPTS_ENABLED, CONF_SESSION, EVENT_WAHA_WHATSAPP

MAX_PENDING_SENDS = 128
MAX_EARLY_ACKS = 8
_STATUS_CHECK_TIMEOUT = 2
_DIRECT_ID = re.compile(
    r"(?P<user>[0-9]{1,20})(?::[0-9]{1,5})?@(?P<domain>c\.us|s\.whatsapp\.net|lid)",
    re.ASCII | re.IGNORECASE,
)
_MESSAGE_KEY = re.compile(r"[A-Za-z0-9.-]{1,256}", re.ASCII)
_STATUS = ("unknown", "server", "error", "delivered", "read")
_ACKS = {
    -1: ("ERROR", 2),
    1: ("SERVER", 1),
    2: ("DEVICE", 3),
    3: ("READ", 4),
    4: ("PLAYED", 4),
}
_DISCONNECTED = {
    "STOPPED",
    "STARTING",
    "SCAN_QR_CODE",
    "PASSKEY_REQUIRED",
    "PASSKEY_CONFIRMATION_REQUIRED",
    "FAILED",
}


def _direct_id(value: object) -> str | None:
    if not isinstance(value, str) or not (match := _DIRECT_ID.fullmatch(value)):
        return None
    local, domain = match.groups()
    if domain.lower() == "lid":
        return f"{local}@lid"
    return f"{local}@c.us" if 7 <= len(local) <= 15 else None


def _outbound_chat(raw_id: object) -> str | None:
    if not isinstance(raw_id, str) or len(raw_id) > 512:
        return None
    direction, _, tail = raw_id.partition("_")
    chat, _, key = tail.partition("_")
    if direction != "true" or _MESSAGE_KEY.fullmatch(key) is None:
        return None
    return _direct_id(chat)


@dataclass(eq=False, slots=True)
class DeliveryAttempt:
    """One already-started outbound attempt, until private correlation succeeds."""

    conversation_id: str
    recipient: str
    client_request_id: str | None
    early: dict[str, int] = field(default_factory=dict)
    tracking: asyncio.Task[None] | None = None
    token: str | None = None
    raw_id: str | None = None
    expires_at: float = 0
    level: int = 0


class DeliveryReceipts:
    """Keep content-free receipt state scoped to this loaded session and route."""

    def __init__(
        self, hass: Any, entry: Any, registry: ChannelRegistry, session: WahaSession
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._registry = registry
        self._session = session.name
        self._account = _direct_id(session.account_id)
        self._connected = session.status == "WORKING" and self._account is not None
        self._stopping = False
        self._account_changed = False
        self._generation = 0
        self._pending: set[DeliveryAttempt] = set()
        self._tracked: dict[str, DeliveryAttempt] = {}

    def _current(self) -> bool:
        runtime = getattr(self._entry, "runtime_data", None)
        observer = getattr(runtime, "outbound_observer", None)
        state = getattr(self._entry, "state", None)
        return bool(
            not self._stopping
            and not self._account_changed
            and getattr(state, "value", state) == "loaded"
            and self._entry.options.get(CONF_DELIVERY_RECEIPTS_ENABLED) is True
            and self._entry.data.get(CONF_SESSION) == self._session
            and getattr(observer, "delivery_receipts", None) is self
        )

    @property
    def generation(self) -> int:
        """Capture the connection fence before starting a backend session read."""
        return self._generation

    def available(
        self, session: WahaSession | None, *, generation: int | None = None
    ) -> bool:
        """Reconcile a verified snapshot. None means confirmed session absence."""
        if not self._current() or (
            generation is not None and generation != self._generation
        ):
            return False
        if session is None:
            self._disconnect()
            return False
        return self._confirm_account(session)

    def stop(self) -> None:
        """Fence callbacks and retire optional work without waiting for provider I/O."""
        self._stopping = True
        self._disconnect()

    def _disconnect(self) -> None:
        self._connected = False
        self._generation += 1
        for attempt in self._pending:
            if attempt.tracking is not None:
                attempt.tracking.cancel()
        self._pending.clear()
        self._tracked.clear()

    def begin(
        self,
        conversation_id: str | None,
        conversation_type: str,
        client_request_id: str | None,
    ) -> DeliveryAttempt | None:
        """Admit a bounded receipt candidate immediately before provider submission."""
        if (
            conversation_type != "direct"
            or conversation_id is None
            or not self._current()
            or not self._connected
            or len(self._pending) >= MAX_PENDING_SENDS
        ):
            return None
        contact = self._registry.resolve_conversation(conversation_id)
        if contact is None:
            return None
        attempt = DeliveryAttempt(conversation_id, contact.recipient, client_request_id)
        self._pending.add(attempt)
        return attempt

    def abandon_untracked(self, attempt: DeliveryAttempt) -> None:
        """Discard failed sends or sends without a private tracking task."""
        if attempt.tracking is None:
            self._pending.discard(attempt)

    def track(
        self,
        attempt: DeliveryAttempt,
        result: WahaMessage,
        tracking: asyncio.Task[str | None],
    ) -> None:
        """Wait for private send tracking without delaying the send response."""
        if attempt in self._pending and result.outcome == "accepted":
            attempt.tracking = asyncio.create_task(
                self._async_track(attempt, result, tracking)
            )

    async def _async_track(
        self,
        attempt: DeliveryAttempt,
        result: WahaMessage,
        tracking: asyncio.Task[str | None],
    ) -> None:
        try:
            chat = _outbound_chat(result.id)
            recipient = _direct_id(result.chat_id)
            if chat is None or recipient != f"{attempt.recipient}@c.us":
                return
            token = await asyncio.shield(tracking)
            if token is None or not self._owns_attempt(attempt):
                return
            contact = await self._registry.async_resolve_chat(chat)
            if (
                contact is None
                or contact.conversation_id != attempt.conversation_id
                or not self._owns_attempt(attempt)
                or self._registry.resolve_message(token, attempt.conversation_id)
                != result.id
            ):
                return

            self._prune()
            if token in self._tracked:
                return
            if len(self._tracked) >= MAX_TRACKED_MESSAGES:
                del self._tracked[next(iter(self._tracked))]
            attempt.token = token
            attempt.raw_id = result.id
            attempt.expires_at = time.monotonic() + MESSAGE_TTL_SECONDS
            early_level = attempt.early.get(token, 0)
            attempt.early.clear()
            self._tracked[token] = attempt
            if early_level:
                self._publish(attempt, early_level)
        except Exception:
            # Optional tracking and bus failures cannot expose provider details or
            # turn an already accepted message into a failed send.
            pass
        finally:
            self._pending.discard(attempt)
            attempt.tracking = None

    def _owns_attempt(self, attempt: DeliveryAttempt) -> bool:
        return (
            self._current()
            and self._connected
            and attempt in self._pending
            and self._same_route(attempt)
        )

    def _same_route(self, attempt: DeliveryAttempt) -> bool:
        contact = self._registry.resolve_conversation(attempt.conversation_id)
        return contact is not None and contact.recipient == attempt.recipient

    def _prune(self) -> None:
        # Insertion order is expiry order. Reading or raising a status cannot
        # refresh the original receipt correlation lifetime.
        now = time.monotonic()
        while self._tracked:
            first = next(iter(self._tracked))
            if self._tracked[first].expires_at > now:
                break
            del self._tracked[first]

    async def async_handle_payload(self, data: Mapping[str, Any]) -> None:
        """Handle only callbacks already authenticated by the private dispatcher."""
        if (
            data.get("session") != self._session
            or ("engine" in data and data["engine"] != "GOWS")
            or not self._current()
        ):
            return
        payload = data.get("payload")
        if not isinstance(payload, Mapping):
            return
        try:
            me = data.get("me")
            account = _direct_id(me.get("id")) if isinstance(me, Mapping) else None
            if data.get("event") == "session.status":
                await self._async_status(payload.get("status"), account)
            elif (
                data.get("event") == "message.ack"
                and self._connected
                and ("me" not in data or (account and account == self._account))
            ):
                await self._async_ack(payload)
        except Exception:
            # Ignore a failed optional lookup/publication. Never expose webhook
            # fields, routing identities or provider exception text.
            return

    async def _async_status(self, status: object, account: str | None) -> None:
        if not isinstance(status, str):
            return
        if status in _DISCONNECTED:
            self._disconnect()
            return
        if status != "WORKING":
            return
        if self._account is not None and account not in (None, self._account):
            self._disconnect()
            return
        generation = self._generation
        try:
            async with asyncio.timeout(_STATUS_CHECK_TIMEOUT):
                session = await self._entry.runtime_data.client.async_get_session()
        except WahaSessionNotFoundError:
            session = None
        self.available(session, generation=generation)

    def _confirm_account(self, session: WahaSession) -> bool:
        account = _direct_id(session.account_id)
        if account is not None and self._account not in (None, account):
            self._account_changed = True
        if (
            session.name != self._session
            or session.status != "WORKING"
            or account is None
            or self._account_changed
        ):
            self._disconnect()
            return False
        # A lookup started while offline cannot retire a newly connected send.
        if not self._connected:
            self._generation += 1
        self._account = account
        self._connected = True
        return True

    async def _async_ack(self, payload: Mapping[str, Any]) -> None:
        raw_id = payload.get("id")
        chat = _outbound_chat(raw_id)
        ack = payload.get("ack")
        if (
            payload.get("fromMe") is not True
            or chat is None
            or _direct_id(payload.get("from")) != chat
            or payload.get("participant") is not None
            or payload.get("to") is not None
            or type(ack) is not int
            or ack not in _ACKS
        ):
            return
        name, level = _ACKS[ack]
        if "ackName" in payload and payload["ackName"] != name:
            return

        self._prune()
        token = self._registry.message_token(raw_id)
        tracked = self._tracked.get(token)
        # Capture the attempts that existed when this callback began. An await
        # for verified LID resolution can overlap admission of another send.
        pending = tuple(self._pending)
        if tracked is None and not pending:
            return
        generation = self._generation
        contact = await self._registry.async_resolve_chat(chat)
        if (
            contact is None
            or generation != self._generation
            or not self._current()
            or not self._connected
        ):
            return

        current = self._tracked.get(token)
        if current is not None:
            if (current is tracked or current in pending) and (
                current.conversation_id == contact.conversation_id
            ):
                self._publish(current, level)
            return
        for attempt in pending:
            if (
                attempt in self._pending
                and attempt.conversation_id == contact.conversation_id
                and attempt.recipient == contact.recipient
                and (token in attempt.early or len(attempt.early) < MAX_EARLY_ACKS)
            ):
                attempt.early[token] = max(attempt.early.get(token, 0), level)

    def _publish(self, attempt: DeliveryAttempt, level: int) -> None:
        token = attempt.token
        if (
            token is None
            or attempt.expires_at <= time.monotonic()
            or level <= attempt.level
            or not self._same_route(attempt)
            or self._registry.resolve_message(token, attempt.conversation_id)
            != attempt.raw_id
        ):
            return
        attempt.level = level
        status = _STATUS[level]
        self._hass.bus.async_fire(
            EVENT_WAHA_WHATSAPP,
            {
                "schema_version": 1,
                "event_id": self._registry.event_token(
                    f"delivery:{attempt.conversation_id}:{token}:{status}"
                ),
                "type": "message.delivery",
                "config_entry_id": self._entry.entry_id,
                "conversation_id": attempt.conversation_id,
                "conversation_type": "direct",
                "client_request_id": attempt.client_request_id,
                "occurred_at": datetime.now(UTC).isoformat(),
                "status": status,
                "message": {"id": token},
            },
        )
