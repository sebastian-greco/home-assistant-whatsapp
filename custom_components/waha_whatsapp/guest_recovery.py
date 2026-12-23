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
        self._pending: dict[frozenset[str], str] = {}
        self._refreshes = 0
        self._failures = 0
        self._exhausted = 0

    @property
    def diagnostics(self) -> dict[str, Any]:
        return {
            "pending_participants": len(self._pending),
            "retry_scheduled": self._cancel is not None,
            "refresh_attempts": self._refreshes,
            "refresh_failures": self._failures,
            "exhausted": self._exhausted,
        }

    def observe(
        self,
        hint: ParticipantHint,
        known: dict[str, frozenset[str]],
        observed_at: float | None,
    ) -> None:
        """Track expected changes privately, never as membership evidence."""
        if hint.event_id in self._seen:
            return
        self._seen[hint.event_id] = None
        if len(self._seen) > 512:
            del self._seen[next(iter(self._seen))]
        # Always read the current roster, but don't let a historical callback
        # supersede a later verified state or a pending departure.
        if hint.occurred_at is None or (
            observed_at is not None and hint.occurred_at < observed_at
        ):
            return
        for pair in hint.participants:
            aliases = frozenset(
                jid.replace("@s.whatsapp.net", "@c.us") for jid in pair if jid
            )
            aliases = aliases.union(*(known.get(a, ()) for a in aliases))
            for old in tuple(self._pending):
                if not aliases.isdisjoint(old):
                    del self._pending[old]
            if len(self._pending) >= MAX_CHANGED_PARTICIPANTS:
                _LOGGER.warning("Managed group recovery queue full")
                break
            self._pending[aliases] = hint.change_type
        # A new change during backoff deserves its own short retry. Leave an
        # already imminent first check in place even during a webhook burst.
        if self._attempt:
            self.cancel()

    def compare(self, roles: dict[str, str]) -> None:
        """Drop satisfied expectations after a verified, persisted read."""
        for aliases, change in tuple(self._pending.items()):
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
        return "leave" in self._pending.values()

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
