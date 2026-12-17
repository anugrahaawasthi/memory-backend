# macOS: fetch Claude export ZIPs → push to gateway

Cloudflare blocks server-side fetching of claude.ai export links, so the
download happens in a logged-in browser on the Mac, then a single command
ships the files over.

## 1. Request the export

claude.ai → Settings → Privacy → "Export data". The email with download
links arrives in minutes (links expire in 24h — don't sit on them).

## 2. Download the ZIPs

Click each facet link in the email (or open them from a logged-in tab):
`conversations-000.zip`, `memories-000.zip`, `projects-000.zip`,
`feedback-000.zip`, `light_metadata-000.zip`. Large accounts get multiple
conversation parts (`-001.zip`, ...). Collect them in one folder, e.g.
`~/Downloads/claude-export/`.

## 3. Push to the gateway

One-liner (add to shell alias if you like):

```bash
rsync -av --partial ~/Downloads/claude-export/ user@gateway-host:migrations/inbox-claude/
```

(Any hostname that reaches the gateway works, for example its Tailscale name.)

The cron watcher on the gateway picks them up within a minute: unpacks,
redacts, writes vault notes, indexes (`qmd update && qmd embed`), and moves
the ZIPs to `~/migrations/processed/`.

## 4. (If configured) Hermes session import

```bash
ssh user@gateway-host /path/to/hermes/venv/bin/python ~/migrations/hermes_session_import.py
```

Dry-run first if you want to see the payload counts: add `--dry-run`.

## Gotchas

- Don't rename the ZIPs; any `*.zip` in the inbox is ingested, but keeping
  the canonical names makes log lines readable.
- Dropping the `manifest.json` is harmless but ignored — the pipeline is
  ZIP-only.
- Re-importing the same ZIPs is a no-op (content-hash idempotence).
