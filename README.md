# memory-backend

Self-hosted memory pipeline: Claude.ai export → redacted Obsidian vault notes
→ QMD hybrid search → Hermes session history. Runs on the gateway LXC
designed to be setup-agnostic — every external dependency
(embedding endpoint, vault path) is an env var.

## Architecture

```
Claude.ai export (ZIPs, downloaded on user's machine)
        │  drop into ~/migrations/inbox-claude/
        ▼
claude-vault-ingest.sh  (cron * * * * *, flock-guarded)
        │  claude_dump_ingest.py
        │  - unpack facets (conversations/memories/projects/feedback/metadata)
        │  - redact secrets (API keys, tokens, private keys) → [REDACTED]
        │  - write deterministic content-hash .md notes
        ▼
~/Documents/Obsidian Vault/
        ├── ai-chats/claude/          (one note per conversation)
        └── memory/claude-imported/   (memories/projects/feedback/metadata)
        │
        │  qmd update && qmd embed   (content-hash idempotent)
        ▼
~/.cache/qmd/index.sqlite          (BM25 + vectors, derived — never synced)
        │
        │  qmd mcp --http :8181     (retrieval for any agent client)
        ▼
Hermes session store (~/.hermes/state.db)
        └── hermes_session_import.py — imports conversations as real
            sessions via SessionDB.import_sessions(); incremental by
            `updated` date; updated convos get claude-<uuid>-vN ids
```

## Why ZIP-drop and not manifest URLs

Claude export manifests carry one-time URLs that are (a) account-bound and
(b) behind a Cloudflare bot wall. Server-side fetches get a 403 HTML page;
headless browsers can't pass the login challenge. So: the user downloads the
facet ZIPs in their own browser and drops them in `~/migrations/inbox-claude/`.
A helper script for that lives on the user's machine (see docs/mac-upload.md).

## Components

| Path | What it is |
|---|---|
| `scripts/claude_dump_ingest.py` | ZIP → redacted vault notes → qmd index |
| `scripts/hermes_session_import.py` | vault notes → Hermes sessions (incremental, dry-run-able) |
| `scripts/claude-vault-ingest.sh` | cron wrapper the watcher invokes |
| `embed-server/server.mjs` | OpenAI-compatible `/v1/embeddings` on :8010 backed by node-llama-cpp |
| `embed-server/qmd-services-guard.sh` | cron health-guard: keeps embed server (:8010) + MCP (:8181) alive |
| `skills/claude-export-ingest-SKILL.md` | Hermes agent skill (operator procedure) |
| [`memory-core`](https://github.com/anugrahaawasthi/memory-core) | Shared-memory MCP server (observations + search) — deployed alongside, registered in Hermes as `memory` |
| [`qmd` fork](https://github.com/anugrahaawasthi/qmd) | The engine: collections, hybrid query, embedding (patched) |

## Environment contract

| Var | Meaning | Example |
|---|---|---|
| `QMD_EMBED_MODEL` | embed model URI (hf: or path) | `hf:ggml-org/embeddinggemma-2-GGUF/embeddinggemma-2-Q8_0.gguf` |
| `QMD_EMBED_API_BASE_URL` | external OpenAI-compatible endpoint | `http://localhost:8010/v1` |
| `QMD_ENABLE_LOCAL_MODELS` | `0` = never load local GGUF in qmd CLI | `0` |
| `QMD_LLAMA_GPU` | `false` = CPU-only llama.cpp | `false` |
| `OBSIDIAN_VAULT_PATH` | vault root | `/home/hermes/Documents/Obsidian Vault` |

## Embedding model

Currently **EmbeddingGemma 2** (`gemma-embedding2` arch, 512-dim MRL output,
same prompt format as v1). Requires llama.cpp ≥ b11512 (support merged
2026-10-06). See docs/embeddinggemma2-build.md for the node-llama-cpp
local-build recipe.

## Idempotence guarantees

- Note filenames are content-hash-derived: re-ingest never duplicates.
- `write_note` skips the write when content is unchanged (ignoring the
  volatile `imported` date) → mtime unchanged → `qmd update` treats the
  file as unchanged → `qmd embed` only embeds hashes missing vectors.
- `hermes_session_import.py` tracks `source_id → {updated, version}` in
  `~/migrations/hermes_session_state.json`; unchanged conversations are
  skipped, updated ones import as a new versioned session.

## Docs

- `docs/embeddinggemma2-build.md` — building llama.cpp b11512 for node-llama-cpp
- `docs/mac-upload.md` — fetching export ZIPs on macOS and pushing to the gateway

## Setup

```bash
# cron: watcher
* * * * * flock -n /tmp/claude-vault-ingest.lock ~/.local/bin/claude-vault-ingest >> ~/migrations/ingest.log 2>&1
# cron: services guard
* * * * * ~/apps/qmd-services-guard.sh
```
