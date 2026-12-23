"""Bounded in-memory recovery for managed-group roster lag."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from .guest_webhook import MAX_CHANGED_PARTICIPANTS, ParticipantHint

_LOGGER = logging.getLogger(__name__)
RETRY_DELAYS = (2, 5, 15, 45, 120)
# WAHA refreshes *all* groups in the session. Charge failed attempts too.
REFRESH_COOLDOWN = 120


def _older(timestamp: float, other: float) -> bool:
    """Whole-second timestamps cannot order changes within the same second."""
    if timestamp == int(timestamp) or other == int(other):
        return int(timestamp) < int(other)
    return timestamp < other


def _supersedes(change: str, occurred_at: float, pending: tuple[str, float]) -> bool:
    """Keep the latest departure until a strictly newer join or a verified exit."""
    kind, when = pending
    if kind == "leave":
        return change in ("leave", "join") and _older(when, occurred_at)
    return not _older(occurred_at, when)


class GuestRecovery:
    """Coalesce checks for one entry. Only verified reads confirm changes."""

    def __init__(self, schedule: Callable, retry: Callable) -> None:
        self._schedule = schedule
        self._retry = retry
        self._cancel: Callable[[], None] | None = None
        self._token: object | None = None
        self._attempt = 0
        self._next_refresh = 0.0
        self._refreshed = False
        self._seen: dict[str, None] = {}
        self._latest: dict[str, tuple[str, float]] = {}
        self._pending: dict[frozenset[str], tuple[str, float]] = {}
        self._refreshes = 0
        self._failures = 0
        self._exhausted = 0
        self.departure_overflow = False

    @property
    def diagnostics(self) -> dict[str, Any]:
        return {
            "pending_participants": len(self._pending),
            "retry_scheduled": self._cancel is not None,
            "refresh_attempts": self._refreshes,
            "refresh_failures": self._failures,
            "exhausted": self._exhausted,
            "departure_overflow": self.departure_overflow,
        }

    def _make_room(self, change: str) -> bool:
        """Prefer departures and fail closed if even those exceed capacity."""
        if len(self._pending) < MAX_CHANGED_PARTICIPANTS:
            return True
        if change == "leave":
            evict = next(
                (key for key, (kind, _) in self._pending.items() if kind != "leave"),
                None,
            )
            if evict is not None:
                del self._pending[evict]
                return True
            self.departure_overflow = True
        _LOGGER.warning("Managed group recovery queue full")
        return False

    def observe(
        self,
        hint: ParticipantHint,
        known: dict[str, tuple[frozenset[str], float]],
    ) -> None:
        """Track expected changes privately, never as membership evidence."""
        if hint.event_id in self._seen:
            return
        self._seen[hint.event_id] = None
        if len(self._seen) > 512:
            del self._seen[next(iter(self._seen))]
        # An unrelated read may finish between two simultaneous callbacks.
        # Order hints only against the same participant's changes.
        if hint.occurred_at is None:
            return
        added = False
        for pair in hint.participants:
            aliases = frozenset(
                jid.replace("@s.whatsapp.net", "@c.us") for jid in pair if jid
            )
            previous = [known[a] for a in aliases if a in known]
            if any(_older(hint.occurred_at, changed) for _, changed in previous):
                continue
            aliases = aliases.union(*(group for group, _ in previous))
            # A matching snapshot can satisfy a rejoin without creating a
            # transition. Keep its time so an older leave cannot undo it.
            if hint.change_type in ("join", "leave") and any(
                not _supersedes(hint.change_type, hint.occurred_at, self._latest[a])
                for a in aliases
                if a in self._latest
            ):
                continue
            overlap = [old for old in self._pending if not aliases.isdisjoint(old)]
            if not all(
                _supersedes(hint.change_type, hint.occurred_at, self._pending[old])
                for old in overlap
            ):
                continue
            for old in overlap:
                del self._pending[old]
            if not self._make_room(hint.change_type):
                break
            self._pending[aliases] = (hint.change_type, hint.occurred_at)
            if hint.change_type in ("join", "leave"):
                for alias in aliases:
                    self._latest.pop(alias, None)
                    self._latest[alias] = (hint.change_type, hint.occurred_at)
                    if len(self._latest) > 1024:
                        del self._latest[next(iter(self._latest))]
            added = True
        # A new change during backoff deserves its own short retry. Leave an
        # already imminent first check in place even during a webhook burst.
        if added and self._attempt:
            self.cancel()

    def compare(self, roles: dict[str, str]) -> None:
        """Drop satisfied expectations after a verified, persisted read."""
        for aliases, (change, _) in tuple(self._pending.items()):
            active = {roles[a] for a in aliases if a in roles}
            if (
                (change == "join" and active)
                or (change == "leave" and not active)
                or (change == "promote" and active & {"admin", "superadmin"})
                or (change == "demote" and "participant" in active)
            ):
                del self._pending[aliases]
        if not self._pending:
            self.cancel()

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    @property
    def uncertain_departure(self) -> bool:
        return any(change == "leave" for change, _ in self._pending.values())

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel()
        self._token = self._cancel = None
        self._attempt = 0
        self._refreshed = False

    def schedule(self) -> None:
        if not self.pending or self._cancel is not None:
            return
        if self._attempt == len(RETRY_DELAYS):
            self._exhausted += 1
            _LOGGER.warning(
                "Managed group change still unconfirmed after retries. "
                "Check the WAHA roster and managed guest group diagnostics"
            )
            # Only unresolved departures must continue to block routing.
            self._pending = {
                key: value
                for key, value in self._pending.items()
                if value[0] == "leave"
            }
            self._attempt += 1
        if self._attempt >= len(RETRY_DELAYS):
            return
        token = self._token = object()

        async def run(_now: Any) -> None:
            await self._retry(token)

        self._cancel = self._schedule(RETRY_DELAYS[self._attempt], run)

    def start_retry(self, token: object) -> bool:
        """Reject fired callbacks superseded while waiting for the manager lock."""
        if self._token is not token:
            return False
        self._cancel = self._token = None
        self._attempt += 1
        return True

    def claim_refresh(self) -> bool:
        now = time.monotonic()
        if not self.pending or self._refreshed or now < self._next_refresh:
            return False
        self._refreshed = True
        self._next_refresh = now + REFRESH_COOLDOWN
        self._refreshes += 1
        return True

    def warn(self, *, failed: bool) -> None:
        if failed:
            self._failures += 1
        _LOGGER.warning(
            "Managed group cache refresh %s. Retrying roster checks with backoff",
            "failed" if failed else "did not confirm the change",
        )
