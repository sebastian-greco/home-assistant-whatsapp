# Home Assistant WhatsApp

Send WhatsApp messages from Home Assistant with `notify.send_message`.
You can also send actionable polls, reply to incoming messages and notify
an existing WhatsApp group. [WAHA](https://waha.devlike.pro/) runs on your
own hardware and connects to WhatsApp as a linked device.

> **Use a dedicated number you can afford to lose.** WAHA uses an unofficial
> WhatsApp protocol. WhatsApp can restrict the account. Keep another tested
> notification channel for critical alerts.

## Requirements

You need Home Assistant **2026.7.0 or newer**, [HACS](https://www.hacs.xyz/),
a phone with the dedicated WhatsApp account, and a WAHA server. Keep Core
updated for security fixes to its HTTP libraries. Choose one setup path.

| Your setup | What to install |
| --- | --- |
| Home Assistant OS on `amd64` (x86-64) | [Install the HAOS app](#install-the-haos-app), then [the HACS integration](#install-the-hacs-integration). |
| Already running WAHA, using Home Assistant Container, or on another architecture such as ARM | Run WAHA separately on your private network. [Install the HACS integration](#install-the-hacs-integration) and [connect manually](#connect-an-external-waha-server). |

**WAHA for Home Assistant** is the experimental HAOS app. It runs WAHA,
keeps the session across restarts and provides the QR code in the sidebar.
**WAHA WhatsApp** is the integration that creates notify entities and
receives events. They update separately and share one repository URL.

```text
https://github.com/sebastian-greco/home-assistant-whatsapp
```

## Install the HAOS app

1. Open **Settings → Apps → Install app**. In the app store menu, select
   **Repositories**, add the URL above and refresh the store.
2. Install **WAHA for Home Assistant**. Under **Configuration**, set **API key**
   to a random secret of at least 16 characters (32 or more recommended).
   Save it. Keep the session name `default`, automatic media downloads off
   and host port `3000` disabled.
3. Start the app, enable **Show in sidebar** and open **WAHA**.
4. When the session shows `SCAN_QR_CODE`, select **Show QR**. On the dedicated
   phone, open **WhatsApp → Linked devices → Link a device** and scan it.
5. Wait for the session to say **`WORKING`**. The panel can show **Online**
   before WhatsApp is connected.

See the [app guide](waha/DOCS.md) for settings, backups and upgrades.

## Install the HACS integration

1. In **HACS**, search for **WAHA WhatsApp**.
2. If missing, open the HACS menu → **Custom repositories**, paste the
   repository URL above, choose **Integration** and add it. If HACS says
   **Repository already exists in the store**, close the dialog and search
   for `WAHA` in HACS. Clear any filters hiding available downloads.
3. Open **WAHA WhatsApp**, select **Download** and restart **Home Assistant**.
   Adding a repository alone does not install the integration.
4. For the HAOS app, open **Settings → Devices & services** and configure
   the discovered **WAHA WhatsApp** card. If missing, restart the **WAHA for
   Home Assistant** app once to repeat discovery. Supervisor supplies the
   internal address and API key privately.
5. For a separate WAHA server, [connect manually](#connect-an-external-waha-server).
   Once connected by either method, [add a contact](#add-contacts).

See the HACS guides for [custom repositories](https://www.hacs.xyz/docs/faq/custom_repositories/)
and [downloading an integration](https://www.hacs.xyz/docs/use/repositories/dashboard/).

### Connect an external WAHA server

1. Link the account on your WAHA server and check that its session is
   `WORKING`. Home Assistant must reach WAHA, and WAHA must reach Home
   Assistant's internal URL for local callbacks. Check both directions,
   especially across containers or VLANs.
2. Open **Settings → Devices & services → Add integration → WAHA WhatsApp**.
3. Enter the WAHA base URL (for example `http://192.168.1.20:3000` on a
   trusted LAN, without `/api` or `/dashboard`), API key and exact session
   name (usually `default`). Use the final URL because authenticated requests
   reject redirects. The key must allow reading and updating the session.
   The integration registers a signed, local-only webhook.

## Add contacts

Under **Settings → Devices & services → WAHA WhatsApp**, select **Add WhatsApp
recipient**. Use a second WhatsApp account as your test recipient.

- Enter the international phone number including country code (7–15 digits).
- Enter a contact name or select an existing Home Assistant Person to use
  their name. Recipients do not need a Home Assistant user.
- Save and find the new `notify` entity in the entity picker. Use its actual
  ID wherever the examples show `notify.waha_seba`.

A Person link is optional. It exposes `person_entity_id` on the notify entity
and can attribute poll votes to a linked active user. The integration does
not change the Person or publish the phone number as a state attribute.

## Send a notification

In **Developer tools → Actions**, switch to YAML mode, replace the example
entity ID and run this action.

```yaml
action: notify.send_message
target:
  entity_id: notify.waha_seba
data:
  title: WhatsApp test
  message: Home Assistant can send through WAHA.
```

Check the recipient's phone for a bold title followed by the message.
For an automation, add the same action under `actions:` as a list item.

### Receive a WhatsApp message

In **Developer tools → Events**, start listening for `waha_whatsapp_event`.
From the configured recipient's phone, send `ping` to the linked number.
Look for `type: message.received`, `conversation_type: direct` and
`message.text: ping`. No reply is sent automatically. Try the
[ping-to-pong automation](docs/AUTOMATIONS.md#receive-a-whatsapp-message)
or the [manual reply and poll tests](docs/VERIFY.md).

### Send an actionable notification

Use [`waha_whatsapp.send_poll`](docs/AUTOMATIONS.md#send-an-actionable-notification)
for one individual contact. By default, choosing an action and leaving it
selected for five seconds fires `mobile_app_notification_action`, so you can
reuse Companion App handlers.

The integration does not call services, enforce workflow expiration, or send
a confirmation on your behalf. Check that the action is still valid
in your automation.

### Send to an existing WhatsApp group

1. Use GOWS 2026.8.2 or newer and confirm the linked account is a member.
   Get the exact group ID ending in `@g.us` from your WAHA administrator or
   the private [WAHA groups API](https://waha.devlike.pro/docs/how-to/groups/)
   (`GET /api/{session}/groups`). The integration does not browse groups.
2. Choose **Add WhatsApp group** on the integration. Enter a label and the
   group ID or its numeric part. **Add WhatsApp recipient** is for phone
   numbers only.
3. Turn on **Enable this group destination** and save. This enables incoming
   group events as well as sends. Use the group's notify entity in the same
   action above. Everyone in the chat can see the message.

Group polls are unsupported. [General groups](docs/CHANNEL_API.md#explicit-general-groups)
leave membership unchanged. The separate [managed guest group](docs/GUEST_GROUPS.md)
can create a group and manage roles. Review its [live test checklist](docs/GUEST_GROUP_HA_TEST.md)
before enabling it. From integration 1.10.5, it checks participant changes
immediately, [retries delayed updates](docs/GUEST_GROUPS.md#when-membership-changes)
and checks again on reconnect and every 30 minutes. Live verification is pending.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No WAHA integration card | Confirm the HACS **download** finished, restart Home Assistant, then restart the app for discovery. For an external server, add the integration manually. |
| App online but session stuck at `STARTING` or `FAILED` | Check the app log for `Client outdated (405)`. [Update the app in place](waha/DOCS.md#upgrade-the-app). App 0.2.5 introduced GOWS 2026.11.1. Preserve the session and API key. |
| Sidebar returns `403` | Open WAHA from Home Assistant as an administrator. The [sidebar requires Supervisor ingress](waha/DOCS.md#controls-and-logs). Leave the host ports closed. |
| No notify target | Add a recipient to the connected integration. Check the actual entity ID and look for `waha_whatsapp` errors under **Settings → System → Logs**. |
| Sends work but messages, reactions or votes never arrive | Update the HACS integration and restart Home Assistant. Version 1.10.3 fixes callbacks on custom Core ports. [Check the webhook route](docs/VERIFY.md#check-the-webhook-route) and test with a fresh message or poll. |
| `get_media` returns `invalid_media` for forwarded audio | Update the HACS integration to 1.11.1 or newer and restart Home Assistant. Try a fresh test recording. If retrieval still fails, [check the validation warning](docs/MEDIA_API.md#inbound-voice-notes-and-forwarded-audio-without-an-eos-flag). |

Keep port 3000 private and restrict sidebar access to administrators. Enable
WhatsApp two-step verification and keep the SIM and recovery email accessible.
Message text can appear in Home Assistant events and automation traces.
When [reporting an issue](https://github.com/sebastian-greco/home-assistant-whatsapp/issues),
include versions, the failing step and [sanitized diagnostic counts](docs/VERIFY.md#optional-safety-and-troubleshooting-checks).
Keep keys, QR codes, webhook URLs, phone numbers and private messages out of reports.

## Guides and API reference

| Goal | Guide |
| --- | --- |
| Send to a one-off number, handle votes or reply to a message | [Automation examples](docs/AUTOMATIONS.md) |
| Move from mobile notifications or Kapso | [Notification migration](docs/NOTIFICATION_MIGRATION.md) |
| Recognize private slash commands without automatically running actions | [Commands](docs/COMMANDS.md) |
| Notify guests or reply privately during a stay | [Guest setup](docs/GUEST_GROUPS.md) · [Automations](docs/GUEST_GROUP_AUTOMATIONS.md) · [Events and actions](docs/GUEST_GROUP_API.md) |
| Track delivery and read status for individual contacts | [Outbound delivery receipts](docs/CHANNEL_API.md#outbound-delivery-receipts) |
| Discover features, observe sends, track requests or recover application poll votes | [Communication API](docs/CHANNEL_API.md) · [Application polls](docs/CHANNEL_API.md#application-poll-selections) |
| Send or retrieve voice notes, audio, images and PDFs | [Media API](docs/MEDIA_API.md) · [Live checks](docs/MEDIA_HA_TEST.md) |
| Mark a message read or show typing | [Activity API](docs/ACTIVITY_API.md) |

Outbound observations and authenticated media transfers are off by default.
Media and activity actions require GOWS 2026.9.1 or newer and an active
Home Assistant administrator. Keep `download_media: false` for
on-demand retrieval.

## Versions and development

See the [integration changelog](CHANGELOG.md), [app changelog](waha/CHANGELOG.md)
and [release procedure](RELEASING.md). The project requires Python 3.14.2
or newer. CI uses Python 3.14, uv 0.14.0 and Node.js 24.24.0.

`uv audit --locked` checks the development packages in `uv.lock` and needs
network access. Home Assistant supplies the integration's runtime libraries.
The [app build scans the container separately](RELEASING.md#dependency-updates-and-checks).

```bash
uv audit --locked
uv run --locked ruff check .
uv run --locked python scripts/check_version.py
uv run --locked python -m compileall -q custom_components tests
uv run --locked pytest
node --check waha/run.mjs
node --check waha/control.mjs
node --check waha/discovery.mjs
node --test waha/tests/*.test.mjs
```
