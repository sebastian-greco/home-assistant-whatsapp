# WAHA for Home Assistant

## Before starting

This experimental app runs on Home Assistant OS on **amd64** (x86-64).
It runs WAHA and manages one linked session. Install **WAHA WhatsApp** in
HACS separately for Home Assistant notify entities and events. Use a
dedicated number because WhatsApp can restrict accounts using WAHA.

If the app is not installed yet, go to **Settings → Apps → Install app**.
Open **Repositories** from the app store menu, add the following URL, refresh
the store and install **WAHA for Home Assistant**.

```text
https://github.com/sebastian-greco/home-assistant-whatsapp
```

## Configuration

Only the API key needs a value for a standard installation.

| Option | Default | Guidance |
| --- | --- | --- |
| API key (`api_key`) | Required | Generate a random secret of at least 16 characters, preferably 32 or more. Supervisor supplies it privately to the integration. |
| Session name (`session_name`) | `default` | Keep this stable after linking. Use 1–64 letters, digits, underscores or hyphens. |
| Linked device name (`device_name`) | `Home Assistant` | Name shown in WhatsApp under Linked devices (1–64 characters). |
| Create session automatically (`auto_create_session`) | On | Create and start the configured session if missing. |
| Log level (`log_level`) | `info` | Use `debug` temporarily for troubleshooting. Review logs for private data before sharing. |
| Download incoming media (`download_media`) | Off | Keep off for on-demand transfers. Enable authenticated media transport separately in the integration if needed. |

Keep the **Network** mapping for `3000/tcp` disabled. The sidebar and
integration use the private app network.

## First start

1. Set `api_key` in the Configuration tab and save.
2. Start the app.
3. Enable **Show in sidebar** if Home Assistant did not enable it automatically.
4. Open **WAHA** in the sidebar. If automatic creation is off and the panel
   says **No session yet**, select **Create session**. For a stopped session,
   select **Start**.
5. When the session reports `SCAN_QR_CODE`, select **Show QR**.
6. On the phone holding the dedicated house WhatsApp account, open **Linked devices**, select **Link a device**, and scan the QR.
7. Wait for the session to become `WORKING`. **Online** means the WAHA
   service is reachable and can appear before WhatsApp is connected.

## Connect the Home Assistant integration

1. Search for **WAHA WhatsApp** in HACS. If missing, add the repository
   above under **Custom repositories** with type **Integration**. If it
   already exists in the store, close the dialog and search for `WAHA`.
2. Select **Download** in HACS and restart Home Assistant.
3. In **Settings → Devices & services**, confirm the discovered **WAHA
   WhatsApp** card. If missing, restart this app once to repeat discovery.
4. Choose **Add WhatsApp recipient**. Enter an international phone number
   and either a contact name or an existing Home Assistant Person.
5. [Send a test notification](https://github.com/sebastian-greco/home-assistant-whatsapp#send-a-notification)
   with the recipient's actual notify entity.

If sends work but inbound messages and poll votes do not, check the
[integration webhook route](https://github.com/sebastian-greco/home-assistant-whatsapp/blob/main/docs/VERIFY.md#check-the-webhook-route).
The app and HACS integration have separate updates.

## Upgrade the app

If the app is running and WAHA shows Online but the session stays in
`STARTING` or shows `FAILED`, check **Settings → Apps → WAHA for Home Assistant → Log**.
`Client outdated (405)` means WhatsApp rejected the bundled client. Update
the WAHA app in place. Restarting the same image or updating HACS alone
leaves the client version unchanged.

Before updating, create a cold backup of the WAHA app and confirm
it includes the app's `/data` session data. The cold backup briefly stops WAHA
so its database is copied consistently. Keep that backup until the upgraded
session has been checked.

Select **Update** on the app page. Home Assistant restarts the app. Do not
uninstall the app, delete or clear `/data`, log out the WhatsApp session, or
change its session name or API key as an upgrade step. The update keeps the
existing `/data` volume and configured API key, and reuses the stored session
data. The HACS integration is versioned separately.

Check the app version in **Settings → Apps → WAHA for Home Assistant**.
The sidebar shows the WAHA engine version. App 0.2.5 introduced GOWS
2026.11.1. App 0.2.6 updates Node.js, Debian packages and sidebar security,
so the engine version stays at 2026.11.1.

After the app starts, open the WAHA sidebar panel and check that the
linked session reaches `WORKING`. Confirm
the discovered **WAHA WhatsApp** integration is still connected. Then use the
integration to send a harmless test message and a new actionable poll. Select
its test option and verify the response event. Do not reuse an old poll.
Follow the [verification checklist](https://github.com/sebastian-greco/home-assistant-whatsapp/blob/main/docs/VERIFY.md)
for a test poll and expected events.

For on-demand media retrieval, the app sets `WAHA_BASE_URL` to
`http://<Supervisor-discovered-host>:3000` (underscores in `HOSTNAME` are
normalized to hyphens). This matches the private host the integration uses
even though WAHA binds its HTTP listener to `0.0.0.0`. Keep
`download_media` false so event/API defaults stay disabled. Exact-message
retrieval applies `downloadMedia=true` per request. Separately managed WAHA
installations need the same reachable base URL and version/engine checks.

If rollback is needed, use the Home Assistant cold-backup restore procedure
with the pre-update app backup that includes session data and configuration.
A linked-session restore has not been verified.

## Controls and logs

Open **WAHA** from the Home Assistant sidebar to check the engine version,
scan a QR code or start, stop and restart the session. Use **Settings →
Apps → WAHA for Home Assistant** to start or stop the whole container and
inspect full logs.

From app 0.2.6, the panel accepts requests only through Supervisor ingress.
If you see `403`, sign in to Home Assistant as an administrator and reopen
the panel there. Keep port 8099 private. The container checks its own
health over loopback. Opening the WAHA API port does not grant panel access.

WAHA's native dashboard does not currently understand Home Assistant's tokenized ingress base path. It is therefore not the default sidebar UI. Only on a trusted private network, for temporary debugging, map container port `3000/tcp` to an unused host port in the Network section, then open `http://HOME_ASSISTANT_IP:PORT/dashboard`. Sign in as `admin` and use the configured API key as the password. Remove the port mapping afterward.

The prebuilt `ghcr.io/sebastian-greco/ha-waha` package is public so fresh HAOS
installations can pull it without registry credentials.

## Security

- Do not forward WAHA port 3000 from your router or expose it through a public reverse proxy.
- Keep the app sidebar restricted to Home Assistant administrators.
- Keep `download_media` disabled when using per-message retrieval; enabling it
  turns on automatic event/API downloads.
- Store the dedicated eSIM in a recoverable phone, enable WhatsApp two-step verification, and add a recovery email.
- WAHA uses an unofficial WhatsApp protocol. A dedicated number reduces impact but does not remove the risk of account restriction.

## Resource use

The browserless GOWS engine uses roughly 200 MB RAM per session according to
[WAHA’s guidance](https://waha.devlike.pro/docs/overview/faq/). Actual use
varies during login, synchronization and message activity.
