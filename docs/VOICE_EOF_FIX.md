# Inbound voice-note EOF compatibility fix

Integration 1.8.1 fixed a transport rejection in 1.8.0. The original tests
used app 0.2.4 and GOWS 2026.9.1. For current requirements, see the
[media guide](MEDIA_API.md#enablement-and-requirements).
There are no new credentials, public fields, services, options or dependencies.

## Forwarded audio after 1.10.5

In 1.10.5, the same synthetic Ogg/Opus bytes without EOS passed retrieval
as GOWS `ptt` and failed as `audio` at the final EOS check. With EOS both
passed. This reproduces a failure mode for forwarded recordings. The generic
`invalid_media` response alone cannot identify the cause of an earlier failure.

The [current retrieval policy](MEDIA_API.md#inbound-voice-notes-and-forwarded-audio-without-an-eos-flag)
accepts complete inbound Opus for both explicit classifications. The HTTP
regression exercises all four combinations, including a cached lookup and
byte-for-byte download. Downstream decoders still receive the original
stream, including any missing EOS flag.

For a decoder test, use the [synthetic silence with EOS](examples/media-fixtures/synthetic-voice-note.ogg)
and [its counterpart without EOS](examples/media-fixtures/synthetic-voice-note-no-eos.ogg).
Both files are 474 bytes. In a local FFmpeg check, decoding to 16 kHz mono
produced 2,880 samples with EOS and 3,096 without it. Final trimming can
vary with the decoder and recording. Check duration on the decoded samples.

## Original 1.8.1 change

The reported recording passed exact-message retrieval, route bindings, MIME,
Ogg page framing, CRCs and packet completeness. The final EOS flag was absent.
The shared validator required that flag for inbound media as well as uploads,
so retrieval ended with `invalid_media` before the consumer received a file.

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

## Broader release review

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

## Validation and update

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
packets, matching the reported structure. Full HTTP/Node tests used local
test listeners; they made no connection to a live HA or WhatsApp session.

## Verify the fix on a current installation

1. Update **WAHA WhatsApp** through the supported HACS flow and perform its
   required reload/restart. This source task does neither on a live server.
2. Keep `download_media: false`. Use a working session and the
   [current app upgrade instructions](../waha/DOCS.md#upgrade-the-app)
   if WhatsApp rejects the bundled client.
3. Verify scoped `get_media` and the authenticated binary GET using a fresh
   voice note and a forward. Check each download against its own size and
   digest, and confirm the consumer can decode both. References from an
   earlier failure may already have reached their fixed one-hour expiry.
4. Have the owner send one fresh WhatsApp voice note and receive a contextual
   reply through the existing consumer/egress path.

Source, decoder and synthetic HTTP checks are not a successful live phone
end-to-end test. The household's runtime integration, consumer and HA state
are unchanged by this source work. Prefer disabling media while preserving
private stores over a source rollback. Keep the same request IDs for pending
or unknown sends and never reset the ledger to force a retry. If returning to
1.8.0 through the supported update flow, preserve private stores and reconcile
outstanding sends first; that version restores both lifecycle defects above
and rejects the affected no-EOS notes again.
