# Notifications & Webhooks

PhotoUnbox supports **Ntfy** push notifications and **generic JSON webhooks**—independently or simultaneously—so you can monitor sync runs, OAuth re-auth issues, backup failures, and expiring Takeout schedules through your preferred alerting stack.

## Ntfy Push Notifications

Set `NTFY_URL` to a combined Ntfy server URL and topic (for example, `http://ntfy/photounbox` or `https://ntfy.sh/my-private-topic`) to receive push notifications with direct action links back to your PhotoUnbox Web UI (`BASE_URL`).

For authenticated self-hosted Ntfy servers or protected `ntfy.sh` topics, also set `NTFY_TOKEN` (or `NTFY_TOKEN_FILE`) to an Ntfy access token (`tk_...`). PhotoUnbox sends it as an `Authorization: Bearer <token>` header and masks it in **System Config** and API responses:

```dotenv
NTFY_URL=https://ntfy.example.com/photounbox
NTFY_TOKEN=tk_your_access_token
```

::: warning Keep credentials out of `NTFY_URL`
PhotoUnbox rejects `NTFY_URL` values containing embedded credentials (`user:pass@host`) or query strings (`?auth=...`) so secrets are never exposed in **System Config** or container logs. Always configure Ntfy authentication via `NTFY_TOKEN`.
:::

## Generic JSON Webhooks (`WEBHOOK_URL`)

Set `WEBHOOK_URL` (or `WEBHOOK_URL_FILE`) to deliver structured `POST` JSON alerts to **Discord**, **Slack**, **Mattermost**, **Gotify**, **Apprise**, **Home Assistant**, **n8n**, or any custom webhook endpoint. Optionally set `WEBHOOK_TOKEN` (or `WEBHOOK_TOKEN_FILE`) to send an `Authorization: Bearer <token>` header.

```dotenv
# Example: Discord, Home Assistant, Gotify, or custom webhook receiver
WEBHOOK_URL=https://hooks.example.com/services/photounbox
# Optional Bearer token for authenticated receivers
WEBHOOK_TOKEN=your_webhook_bearer_token
```

Because webhook URLs frequently embed secret tokens in their path or query string (such as Discord or Gotify endpoints), PhotoUnbox masks both `WEBHOOK_URL` and `WEBHOOK_TOKEN` in **System Config** and only logs the webhook host (`scheme://host`) on errors. Embedded `user:pass@` URL credentials are rejected.

### Webhook JSON Payload Schema

Every alert sends `Content-Type: application/json; charset=utf-8` with top-level compatibility fields (`content` for Discord, `text` for Slack/Mattermost, `title` + `message` for Gotify/Apprise) alongside structured metadata:

```json
{
  "app": "photounbox",
  "event": "sync.finished",
  "title": "PhotoUnbox: Sync Complete",
  "message": "Run #12 | Trigger: cron | Duration: 1m 20s\nBatches: 1 | Imported: 42\nExact dupes skipped: 120",
  "content": "**PhotoUnbox: Sync Complete**\nRun #12 | Trigger: cron | Duration: 1m 20s\n...",
  "text": "PhotoUnbox: Sync Complete\nRun #12 | Trigger: cron | Duration: 1m 20s\n...",
  "priority": "default",
  "tags": ["white_check_mark"],
  "url": "https://photounbox.example.com/runs",
  "actions": [
    { "label": "View Runs", "url": "https://photounbox.example.com/runs" }
  ],
  "timestamp": "2027-01-01T19:00:00+00:00"
}
```

## Alert Events

Click **Send Test** in **System Config → Notifications** at any time to verify all configured channels (`NTFY_URL` and/or `WEBHOOK_URL`). PhotoUnbox sends alerts for:

| Event | Trigger |
|---|---|
| `sync.started` | Scheduled sync discovers one or more new Takeout batches to download/extract. |
| `sync.finished` | Manual and CLI runs always notify; scheduled cron runs notify whenever at least one Takeout batch is processed or an error occurs (quiet no-op cron runs are suppressed). |
| `account.needs_reauth` | A connected Google account's OAuth refresh token is expired, revoked, or unreadable. |
| `account.stale_export` | An enabled account has not processed a new Takeout export within `STALE_EXPORT_ALERT_DAYS` (default `40` days; `0` disables), helping you renew expiring 1-year Takeout schedules before gaps appear. |
| `storage.disk_warning` | A local volume (`/photos`, `/staging`, `/dupes_review`, `/data`, `/backups`, deduplicated per filesystem) crosses **80%** (`warning`) or **92%** (`critical`) usage. Cooldown-guarded for 24 hours per volume, with immediate escalation from `warning` to `critical`. |
| `storage.drive_quota_warning` | A connected Google Drive account's storage quota crosses **80%** (`warning`) or **92%** (`critical`) usage, warning before scheduled Takeout exports fail due to a full Drive. Cooldown-guarded for 24 hours per account, with immediate escalation from `warning` to `critical`. |
| `backup.failed` | An automated SQLite backup fails to write or fails `PRAGMA integrity_check`. |
| `sync.interrupted` | PhotoUnbox restarts while a sync run was still in progress and recovers it cleanly. |

## Home Assistant Integration Example

You can route PhotoUnbox alerts directly into **Home Assistant** using a native Webhook Trigger automation—no extra add-ons required:

1. In Home Assistant, create a new automation with a **Webhook** trigger (enable `POST` and **Local only** if PhotoUnbox runs on the same LAN) and copy its webhook ID (e.g. `photounbox-alerts`).
2. Set `WEBHOOK_URL` in PhotoUnbox:
   ```dotenv
   WEBHOOK_URL=http://homeassistant.local:8123/api/webhook/photounbox-alerts
   ```
3. Use `trigger.json` fields (`event`, `title`, `message`, `priority`, `url`) in your Home Assistant actions—for example, forwarding to the Home Assistant Companion App with tap-to-open links or triggering critical-only alerts:

```yaml
alias: PhotoUnbox Alerts
trigger:
  - platform: webhook
    webhook_id: photounbox-alerts
    allowed_methods:
      - POST
    local_only: true
action:
  - service: notify.mobile_app_phone
    data:
      title: "{{ trigger.json.title }}"
      message: "{{ trigger.json.message }}"
      data:
        url: "{{ trigger.json.url | default('') }}"
        clickAction: "{{ trigger.json.url | default('') }}"
        importance: "{{ 'high' if trigger.json.priority == 'high' else 'default' }}"
```

![PhotoUnbox Sync Runs History](/screenshots/sync-runs-dark.png)
