"""Optional group setup must preserve established WAHA channels."""

from types import SimpleNamespace

import pytest

pytest.importorskip("homeassistant")

from custom_components import waha_whatsapp as integration  # noqa: E402
from custom_components.waha_whatsapp.api import WahaResponseError  # noqa: E402


@pytest.mark.asyncio
async def test_group_webhook_failure_falls_back_to_direct_and_poll_events() -> None:
    calls = []

    async def ensure(
        _url, _secret, *, group_events=False, delivery_receipts=False, supervisor=False
    ):
        assert supervisor
        calls.append(group_events)
        if group_events:
            raise WahaResponseError("group events unavailable")

    client = SimpleNamespace(async_ensure_webhook=ensure)

    result = await integration._async_ensure_channel_webhook(
        client,
        "http://homeassistant:8123/api/webhook/x",
        "secret",
        group_events=True,
        supervisor=True,
    )

    assert result == (False, False)
    assert calls == [True, False]


@pytest.mark.asyncio
async def test_direct_webhook_failure_still_blocks_setup() -> None:
    async def ensure(
        _url, _secret, *, group_events=False, delivery_receipts=False, supervisor=False
    ):
        raise WahaResponseError("baseline webhook unavailable")

    client = SimpleNamespace(async_ensure_webhook=ensure)

    with pytest.raises(WahaResponseError, match="baseline webhook unavailable"):
        await integration._async_ensure_channel_webhook(
            client,
            "http://homeassistant:8123/api/webhook/x",
            "secret",
            group_events=True,
        )


def test_guest_capability_gate_accepts_haos_build_metadata() -> None:
    server = SimpleNamespace(version="2026.9.1+haos", engine="GOWS")
    assert integration._supports_guest_webhooks(server) is True


@pytest.mark.parametrize(
    "supported", [(True, True), (True, False), (False, True), (False, False)]
)
async def test_receipt_subscription_fallback_preserves_existing_events(supported):
    calls = []

    async def ensure(_url, _key, *, group_events, delivery_receipts, supervisor):
        calls.append((group_events, delivery_receipts))
        if (group_events and not supported[0]) or (
            delivery_receipts and not supported[1]
        ):
            raise WahaResponseError("optional event unavailable")
        # No PUT required is also a successful subscription.
        return False

    result = await integration._async_ensure_channel_webhook(
        SimpleNamespace(async_ensure_webhook=ensure),
        "http://example.invalid/hook",
        "synthetic",
        group_events=True,
        delivery_receipts=True,
    )
    assert result == supported
    assert calls[0] == (True, True)
    assert calls[-1] == supported
