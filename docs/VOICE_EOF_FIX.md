# Inbound voice notes and forwarded Ogg/Opus audio

## Integration 1.11.1

The HACS integration can now retrieve ordinary audio, including forwards,
that ends at a complete Ogg/Opus page and packet without the end-of-stream
(EOS) flag. The WAHA HAOS app stays at 0.2.6. There are no new settings,
dependencies or public fields. See the [media requirements](MEDIA_API.md#enablement-and-requirements).

An offline test against 1.10.5 used the same synthetic bytes for two
authenticated, exactly bound downloads. Without EOS, GOWS `ptt` passed and
`audio` failed at the final EOS check. Both passed with EOS. This reproduces
one failure mode. The cause of the earlier live `invalid_media` response
remains unconfirmed.

The [current retrieval policy](MEDIA_API.md#inbound-voice-notes-and-forwarded-audio-without-an-eos-flag)
preserves `voice_note: true` for `ptt` and `voice_note: false` for `audio`.
The HTTP regression covers both classifications with and without EOS,
including a cached lookup and byte-for-byte download. Separate tests drop
a whole page and verify rejection when either the event or the exact-message
lookup reports a different length. Without a trusted length, complete
pages alone cannot establish that the whole recording arrived. Ogg uploads
still require EOS.

For a decoder test, use the [synthetic silence with EOS](examples/media-fixtures/synthetic-voice-note.ogg)
and [its counterpart without EOS](examples/media-fixtures/synthetic-voice-note-no-eos.ogg).
Both files are 474 bytes. In a local FFmpeg check, decoding to 16 kHz mono
produced 2,880 samples with EOS and 3,096 without it. Final trimming can
vary with the decoder and recording. Check duration on the decoded samples.

## Verify the update

Update **WAHA WhatsApp** in HACS and restart Home Assistant. Keep
`download_media: false`. Use the [controlled media checklist](MEDIA_HA_TEST.md)
with a fresh test voice note and a forward. The original references expire
after one hour. Synthetic tests do not establish live phone behavior.

## Original 1.8.1 change

Integration 1.8.0 required EOS for inbound media as well as uploads. A
missing flag caused `invalid_media` even when the stream passed all other
checks. The original 1.8.1 tests used app 0.2.4 and GOWS 2026.9.1.

[RFC 7845 §3](https://www.rfc-editor.org/rfc/rfc7845.html#section-3) anticipates
streams lacking a final EOS page and prohibits decoding incomplete trailing
packets. This fix accepts the narrower case of complete pages and packets only.
The 1.8.1 compatibility policy applied only to authenticated, exactly bound
incoming GOWS PTT with verified Ogg/Opus.

Uploads, ordinary/unknown audio and outbound native voice kept the strict EOS
requirement in 1.8.1. Framing, sequence, serial, continuation, CRC, codec-header,
stream and resource checks remain enforced. Nothing sets an EOS bit, remuxes, repairs
or transcribes the recording. A packet-complete EOF is not a claim that an
entire sentence was recorded.

The public [no-EOS fixture](examples/media-fixtures/synthetic-voice-note-no-eos.ogg)
is derived from the existing synthetic silence recording by clearing only its
last page's EOS flag and recomputing that page's CRC. It is 474 bytes, SHA-256
`8ef7b11eb64a1f0b136f3f0814869daa911e9071ec44254ac5ad4bf0c5ce2688`.
It contains no household recording, transcript or identifier. Its original
EOS counterpart and checksums are in the same fixture directory.

### Review of 1.8.1

Fresh independent **gpt-6-astra at high reasoning** reviews covered the
channel, groups and correlated sends in PR #3, media transport in PR #4,
and the voice-note fix in PR #5. They found two actionable issues:

- A delayed restaging replay could let a retired ledger overwrite newer send
  receipts. New alias writes now require the current, active writer and
  available persistence. Existing exact receipt replays remain read-only.
  A paused-preflight/replacement/second-restart regression verifies that both
  receipts survive and no duplicate backend submission occurs.
- Restarting with all media options disabled left private-cache expiry
  unscheduled. Storage initialization now restores cleanup independently of
  enabling transfers. Direct manager removal also loads shared state before
  deleting its own records; normal successful HA unload already took the
  safe initialization path. Lifecycle tests cover multi-entry preservation,
  actual timer expiry while disabled, and corrupt/unreadable/write-failed
  indexes without resetting state.

The fixes are commits `8e5098e` and `c9c1b60`. There were no minor findings
to defer. The app, engine, public schemas and media defaults remain unchanged.

### Validation of 1.8.1

The regression suite constructs CRC-correct EOS/no-EOS and malformed streams,
exercises the real media manager through a fake authenticated backend, and
checks the authenticated binary route preserves bytes, length and SHA-256.
Structural failures and strict outbound/upload behavior remain covered.
Generated silence can also be decoded with an optional development-only
FFmpeg check; there is no decoder dependency in the integration.

Source validation on 2026-10-18:

- Full pytest with the existing Home Assistant dependency path: **658 passed,
  no skips**. The repository-only environment: **602 passed, 11 skipped**
  because those tests require Home Assistant.
- Node tests: **20 passed**. Ruff, compilation, version checks for `v1.8.1`
  and unchanged `waha-v0.2.4`, Node syntax and whitespace checks passed.
- After both broader-review findings were fixed, a fresh independent
  **Astra High** follow-up found no remaining findings and separately passed
  **189 tests** across correlated sends/storage, media core/lifecycle,
  services and routes.
- **FFmpeg 8.1.2** decoded generated no-EOS silence successfully; the public
  474-byte no-EOS fixture also decoded successfully. Neither check rewrote
  the transport bytes or used a household recording.

The authenticated synthetic HTTP case includes five pages and 35 complete
packets. HTTP and Node tests used local listeners without connecting to a
live HA or WhatsApp session.
