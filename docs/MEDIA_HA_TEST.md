# Media transport live verification checklist

These checks use a live account. Use a controlled conversation and
non-sensitive test content. To check the 1.11.1 retrieval fix, update
**WAHA WhatsApp** in HACS, restart Home Assistant and follow steps 1–4 and 6.
The [synthetic tests](VOICE_EOF_FIX.md) cover the missing end-of-stream
(EOS) flag even if the phone sends a stream with EOS.

1. Confirm a working GOWS 2026.9.1 or newer session and a `WAHA_BASE_URL`
   matching the integration origin. The [HAOS app](../waha/DOCS.md#upgrade-the-app)
   configures this origin automatically starting with app 0.2.4. Note the
   original setting of **Enable authenticated media transport**. Keep the
   app's `download_media` option false and verify event/API auto-download
   defaults remain false.
2. During the approved window, enable media in HA and reload the entry if HA
   requires it. As an HA administrator, call
   `waha_whatsapp.get_channel_capabilities` and check that `media_retrieval`
   is true. Check `media_send` separately before step 5. Confirm automatic
   WAHA downloads remain off.
3. Have a test contact send a fresh voice note, a forward of that note and
   ordinary audio. For wider coverage, include an image and a PDF. Inspect
   the attachment descriptors. GOWS `ptt` maps to `voice_note: true` and
   `audio` to `false`. A forward may arrive as either. Confirm events contain
   no bytes, provider URLs, local paths or raw WAHA IDs.
4. Within one hour, call [`waha_whatsapp.get_media`](MEDIA_API.md#retrieve-an-inbound-attachment)
   using each event's exact IDs. Expect `ready` and the same `voice_note` value
   as the event. Fetch each relative path on the HA origin with admin
   authentication. Check MIME, length and SHA-256 against **that download's**
   receipt. Confirm the consumer can decode both recordings and handles
   ordinary audio according to its own policy. If it transcribes audio, check
   the result and decoded duration there. The integration does no transcription.
   If retrieval fails, keep only the [redacted warning fields](MEDIA_API.md#inbound-voice-notes-and-forwarded-audio-without-an-eos-flag)
   for troubleshooting. Check that Range requests, stale routes and
   non-admin users cannot retrieve bytes.
5. **Optional outbound test.** Stage an image, PDF, ordinary audio, and
   synthetic Ogg/Opus with EOS using the authenticated multipart route.
   Use stable request IDs to send each to the controlled conversation.
   Verify attachments and captions, and native PTT
   for verified Ogg/Opus with `as_voice_note: true`. Check replay does not
   duplicate a send and changed content under the same key conflicts. Never
   automatically retry an `unknown` result. Reconcile it externally first.
6. Restore the original media setting and reload the entry if required.
   If disabled, verify capabilities become false and transfers fail closed.
   Apply the consumer's retention policy to any test copies.
