---
name: claude-export-manifest-ingest
description: "Ingest Claude export ZIP drops into the QMD vault."
version: 2.0.0
author: Hermes Agent
license: Apache-2.0
platforms: [linux]
metadata:
  hermes:
    tags: [claude, export, ingest, migration, vault, qmd]
    related_skills: [ai-context-migration, qmd-vault]
---

# Claude Export Ingest Skill (ZIP-drop pipeline)

## Overview

Claude's data export ships as a **manifest.json** with one-time download URLs
per facet (conversations, memories, projects, feedback, light_metadata). The
pipeline at `~/migrations/claude_dump_ingest.py` on the Hermes server ingests
**downloaded ZIPs only** — it unpacks the facets, redacts, emits vault notes,
and indexes them with QMD.

## Critical constraint: never fetch manifests server-side

Manifest/URL fetching was **removed from the pipeline (Oct 2026)** and must
not be re-added. Why it can't work:

- claude.ai export URLs are **account-bound** — a fetch without the
  requesting account's session gets "Invalid link" even with a real browser.
- They sit behind a **Cloudflare bot wall** — plain HTTP fetch returns a 403
  "Just a moment..." HTML page; the headless browser can't pass the challenge
  on claude.ai/login either.
- URLs are single-use; burned URLs require a fresh export request (Settings →
  Privacy → Export data).

When the user wants automation, the answer is a helper script that runs on
**their own machine** (logged-in browser downloads the ZIPs and transfers
them) — not server-side fetching.

## How to Ingest

1. User downloads the facet ZIPs (`*-000.zip`, possibly `-001.zip`... for
   large conversation batches) in a browser logged into the claude.ai account
   that requested the export, and drops them into `~/migrations/inbox-claude/`.
2. The cron watcher (every minute, `flock`-guarded) ingests any `*.zip`, or
   trigger immediately:

```bash
terminal(command="~/.local/bin/claude-vault-ingest", timeout=600)
```

3. Verify:

```bash
tail -20 ~/migrations/ingest.log
ls ~/migrations/processed ~/migrations/failed
```

Completion criteria: per-ZIP `[<filename>] dump=<hash> -> {...}` stats lines,
ZIPs moved to `~/migrations/processed/`, nothing in `failed/`.

Pitfalls:

- A `manifest.json` in the inbox is now **ignored** (run exits 0 silently).
  If the user says "I dropped the export in", confirm they dropped the ZIPs,
  not the manifest.
- Watch ingest.log growth, not exit codes — the script exits 0 in all
  normal paths.
- Link expiry: Claude export links expire 24h after email delivery.
- Redaction happens before any vault note is written; secrets become
  `[REDACTED]`.

## What lands where

| Category | Vault destination | Evidence class |
|---|---|---|
| conversations | `ai-chats/claude/` (one .md per conversation) | raw-transcript |
| memories | `memory/claude-imported/` | assistant-curated |
| projects | `memory/claude-imported/projects/` | assistant-curated |
| feedback | `memory/claude-imported/feedback/` | assistant-curated |
| light_metadata / unknown | `memory/claude-imported/metadata/` | preserve-only |

Every note carries frontmatter: `source`, `source_id`, `dump` (content
hash), dates, `evidence`, `tags`. Deterministic IDs make re-ingest a no-op.

## Indexing

The ingest runs `qmd update` + `qmd embed` automatically. If the log shows
stats but search misses new notes:

```bash
terminal(command="qmd update && qmd embed", timeout=600)
```

Then verify retrieval with `qmd search '<distinctive phrase from a new chat>'`
— at least one hit per newly imported facet.

## Retrieval After Ingest

Search and retrieval go through the standing services (see qmd-vault
skill): `qmd search` / `qmd query` on the server, or the MCP HTTP API at
`http://localhost:8181/mcp`. Trust ordering: curated `memory/` notes >
verbatim `claude-imported/` > raw transcripts.

Don't use for: Claude Code local JSONL exports (`~/.claude/projects/`) —
different source shape, handled by `ai-context-migration`.

## Verification

- [ ] Per-ZIP stats lines present, no FAILED entries in ingest.log
- [ ] New notes exist under the right vault destinations with frontmatter
- [ ] `qmd search` returns hits for representative phrases from each facet
- [ ] No unredacted secrets in any new note (spot-check for key-like strings)
