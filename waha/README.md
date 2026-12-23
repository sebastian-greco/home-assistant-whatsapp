# WAHA for Home Assistant

Run a linked WhatsApp session on **Home Assistant OS on amd64** (x86-64).
This experimental app bundles WAHA GOWS 2026.11.1. Use a dedicated number
because WhatsApp can restrict accounts using unofficial clients.

- Link by QR code and check the session status in the **WAHA** sidebar.
- Start, stop or restart the session without opening the API port.
- Keep session data under `/data` across restarts and include it in cold backups.
- Connect privately to the **WAHA WhatsApp** HACS integration through
  Supervisor discovery. The integration provides notify entities and events.

Start with the [app guide](https://github.com/sebastian-greco/home-assistant-whatsapp/blob/main/waha/DOCS.md)
for configuration, linking and upgrades. Then follow the
[integration setup and first message](https://github.com/sebastian-greco/home-assistant-whatsapp#install-the-hacs-integration).
