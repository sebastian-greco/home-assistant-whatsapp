# WhatsApp automations

Start with the [first notification](../README.md#send-a-notification) and
[round-trip test](VERIFY.md). The examples below use `notify.waha_seba` as
a placeholder for an individual recipient. Replace it with the entity ID
shown in Home Assistant.

- [Send to a one-off number](#send-to-a-one-off-number)
- [Send a poll and handle the vote](#send-an-actionable-notification)
- [Use a shared notification router](#use-the-same-router-data-as-companion-app-actions)
- [Receive messages and reply](#receive-a-whatsapp-message)

For recipient maps, Person-based routing and a staged rollout alongside
the Companion App, see the [migration guide](NOTIFICATION_MIGRATION.md).

## Send to a one-off number

Use this action for an individual number without adding a recipient. It
does not create a notify entity or allow messages from that number.

```yaml
actions:
  - action: waha_whatsapp.send_message
    data:
      config_entry_id: YOUR_CONFIG_ENTRY_ID
      to: "+39 333 123 4567"
      title: Washing machine
      message: The cycle has finished.
      link_preview: true
```

The automation editor provides a config-entry picker, so the ID does not need
to be typed when building the action in the UI.

## Send an actionable notification

Use `waha_whatsapp.send_poll` when a notification has Companion App-style
`actions`. It targets one configured individual WAHA notify entity and sends a WhatsApp
single-selection poll:

```yaml
actions:
  - action: waha_whatsapp.send_poll
    data:
      entity_id: notify.waha_seba
      title: Sleep mode
      message: Sleep mode starts in two minutes. Do you want to cancel it?
      actions:
        - action: CANCEL_SLEEP_MODE
          title: Cancel
      no_action_title: Keep scheduled
      settle_seconds: 5
```

WhatsApp requires at least two poll options. When there is only one real
action, the integration adds `no_action_title` as a second, non-triggering
choice. Its default label is `No action`. With two or more real actions, each
action becomes one option and no synthetic choice is added.

After the latest choice remains unchanged for `settle_seconds` (five seconds
by default), a real action choice fires the standard Home Assistant event:

```yaml
event_type: mobile_app_notification_action
data:
  action: CANCEL_SLEEP_MODE
```

For a current contact, every settled choice on a new poll also publishes a
`waha_whatsapp_event` with `type: poll.selection_settled`. This includes the
synthetic **No action** choice, for which `poll.action_id` is null. It is an
additional channel event, not a second execution of the action:

```yaml
event_type: waha_whatsapp_event
data:
  schema_version: 1
  type: poll.selection_settled
  conversation_id: direct_opaque_456
  poll:
    message_id: msg_opaque_abc
    selected_option: Cancel
    action_id: CANCEL_SLEEP_MODE
```

The channel event also has `event_id`, `config_entry_id`, `occurred_at`,
`conversation_type: direct`, and the same safe `sender` metadata used for
messages and reactions. Neither event is emitted for a deselection left with
no choice. Polls sent before updating to 1.4.1 have no saved conversation
association, so they continue to produce only the legacy action event.
Automations should not execute the same action from *both* event types.

The `mobile_app_notification_action` event is the same contract used by Home
Assistant Companion App actionable notifications. An existing handler like
this works for either the mobile notification button or the WhatsApp poll without another trigger:

```yaml
triggers:
  - trigger: event
    event_type: mobile_app_notification_action
    event_data:
      action: CANCEL_SLEEP_MODE
```

The integration does not call services, enforce workflow expiration, or send
an automatic confirmation. The receiving automation remains responsible for
conditions, timers, the actual action, and any follow-up notification. This is
important for old polls: add a current-state guard in the action handler when
an action should no longer be valid after the surrounding workflow changes.

When the configured WhatsApp contact has a Person association and that Person
is linked to an active Home Assistant user, the settled event has that user's
ID in `trigger.event.context.user_id`. This mirrors Companion App attribution
and allows one shared action handler to identify who responded. The integration
stores the optional `person_entity_id` and an opaque conversation handle with
the pending poll; it resolves the Person's current user when the vote settles
and never includes the user ID in event data. Contacts without a linked active
user still fire the same action with a null `context.user_id`. WhatsApp
responses use Home Assistant's local event origin.

The five-second correction window handles a quick misclick: a newer vote
replaces the earlier choice and restarts the timer. A poll is consumed after
its first settled choice, including the non-triggering option, so later edits
cannot fire a second event.

The integration automatically registers a private Home Assistant webhook and
adds it to the configured WAHA session for `poll.vote`, `poll.vote.failed`,
`message`, `message.reaction`, and `session.status`. Managed guest groups can subscribe to
additional group events. With Supervisor discovery, WAHA calls
`homeassistant` on the private app network using Home Assistant Core's
listener port and scheme. TLS terminated at a reverse proxy leaves this
internal connection unchanged. If Core serves HTTPS directly, WAHA must
trust the certificate and it must be valid for `homeassistant`.

After a listener change, integration setup replaces old Supervisor callbacks
with the same webhook ID and signing key. Manually configured connections
continue to use Home Assistant's internal URL. Every
request must have WAHA's SHA-512 HMAC signature, and the integration also
correlates the poll message ID, session, and configured recipient before
accepting a vote. Unrelated WAHA webhooks are preserved.

If WAHA reports `poll.vote.failed`, or an authenticated vote fails validation,
the integration deliberately fires no action and sends no automatic message.
Sanitized warnings and per-reason counters appear in Home Assistant diagnostics
without message IDs, contact identifiers, phone numbers, or poll contents.

GOWS can report the poll and voter with WhatsApp's alternate `@lid` identity
even when the poll was sent to a phone-number `@c.us` chat ID. WAHA's serialized
message-ID chat envelope can change with that identity, so the integration
correlates its engine-stable WhatsApp message token and then resolves every LID
through WAHA's session mapping API. The mapped voter and poll destination must
both equal the configured phone-number chat. The private HMAC callback, session,
outgoing direction, option, and timestamp checks also remain required; another
phone-number JID, an unmapped LID, or a group poll is never accepted.

### Use the same router data as Companion App actions

A central notification router can continue accepting `data.actions` from its
callers. For its WhatsApp branch, select the poll action when the list is not
empty and the ordinary notify action otherwise:

```yaml
- variables:
    notification_actions: "{{ data.actions | default([], true) }}"

- if:
    - condition: template
      value_template: "{{ notification_actions | count > 0 }}"
  then:
    - action: waha_whatsapp.send_poll
      continue_on_error: true
      data:
        entity_id: "{{ whatsapp_target }}"
        title: "{{ final_title }}"
        message: "{{ message }}"
        actions: "{{ notification_actions }}"
  else:
    - action: notify.send_message
      continue_on_error: true
      target:
        entity_id: "{{ whatsapp_target }}"
      data:
        title: "{{ final_title }}"
        message: "{{ message }}"
```

Harmless mobile-only action fields can remain in the dictionaries; the
WhatsApp bridge uses only `action` and `title`. Text-input/`REPLY` and `URI`
actions are rejected because a poll cannot preserve those semantics. The
router still decides whether to send to the Companion App, WhatsApp, or both.

## Receive a WhatsApp message

The integration publishes `waha_whatsapp_event` for direct messages,
reactions, and settled poll selections from configured contacts. A new
message does not need to reply to a notification. By default, only configured
contacts can send direct messages into Home Assistant. Enabling a
[managed guest group](GUEST_GROUPS.md) also allows eligible guest routes.
[Explicitly enabled general groups](CHANNEL_API.md#explicit-general-groups)
and the managed group can both publish group events. Filter on
`conversation_type` and the intended sender before replying.
Receiving a message never executes a Home Assistant action by itself. Message and reaction events more than one
hour old, or more than five minutes in the future, are discarded to prevent
stale history from acting like a new request after a reconnect. If WAHA runs
on another machine, keep its clock synchronized with Home Assistant's.

An inbound text event has this shape (IDs are opaque, not phone numbers):

```yaml
event_type: waha_whatsapp_event
data:
  schema_version: 1
  event_id: evt_opaque_123
  type: message.received
  conversation_id: direct_opaque_456
  conversation_type: direct
  sender:
    notify_entity_id: notify.waha_seba
    person_entity_id: person.seba # Omitted if no Person is associated
  message:
    id: msg_opaque_abc
    kind: text
    text: ping
    in_reply_to: null
```

The event also includes `config_entry_id`, `occurred_at`, and an opaque
`sender.contact_id`; `message.in_reply_to` is null unless WAHA supplies a
quoted-message ID. For audio, image, or file messages, `kind` identifies the
type; additive attachment descriptors distinguish verified voice notes from
ordinary audio. Media is retrieved only through the authenticated
[media API](MEDIA_API.md), and no backend URL is exposed. Reactions use
`type: reaction.added` or `reaction.removed`, with a `reaction` object that
contains an emoji and opaque target message ID. Reactions do not trigger
actions automatically. Listen for the event under **Developer tools → Events**
to inspect your installation's exact payload.

This opt-in automation is a safe first test. Replace the entity ID with your
configured contact's notify entity:

```yaml
alias: WAHA ping test
triggers:
  - trigger: event
    event_type: waha_whatsapp_event
    event_data:
      type: message.received
      conversation_type: direct
conditions:
  - condition: template
    value_template: >-
      {{ trigger.event.data.sender.get('notify_entity_id') == 'notify.waha_seba'
         and trigger.event.data.message.kind == 'text'
         and trigger.event.data.message.text | trim | lower == 'ping' }}
actions:
  - action: waha_whatsapp.send_to_conversation
    data:
      conversation_id: "{{ trigger.event.data.conversation_id }}"
      message: pong
```

`send_to_conversation` can be used by any automation or integration that has a
current `conversation_id`. It sends to the conversation identified by the event.
A group conversation replies to the whole group. For private replies to a
current guest, follow the [guest guide](GUEST_GROUPS.md#receive-and-privately-reply-to-a-guest).

Pass `reply_to_message_id` from an inbound
event if you want WhatsApp to quote that particular message; omit it for a
normal message. Quoted-message IDs are retained for a bounded period, while
plain sending remains available as long as the contact is configured.
Changing a contact's phone number creates a new conversation ID; old IDs are
rejected rather than silently sending to the replacement number.
The event bus is best effort, not a durable inbox: WAHA retries are
deduplicated within a bounded window, but delivery and exactly-once execution
are not guaranteed. Consumers performing important actions should use the
event ID to make their work idempotent. Message text can appear in Home
Assistant automation traces, so treat those traces as private.
If the channel's private state cannot be restored at startup, existing
notifications and polls still load while the channel uses temporary
in-memory tracking. Check `inbound_channel.persistence_available` in
diagnostics. When false, quoted-reply mappings and duplicate detection
recorded in memory are lost on reload.

An AI agent can consume the same event with an explicitly enabled automation:
pass `message.text` to Home Assistant's `conversation.process`, then send
`agent_response.response.speech.plain.speech` to the event's
`conversation_id`. Allowlist the contacts and agent you intend to use before
doing this: a conversation agent may have permission to control devices.
The agent's own memory `conversation_id` is separate from the WhatsApp routing
ID and must be stored separately if you want multi-turn context.
