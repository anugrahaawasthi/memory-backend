#!/usr/bin/env bash
# Watch ~/migrations/inbox-claude for Claude export ZIPs and ingest them into the vault.
export OBSIDIAN_VAULT_PATH="/home/hermes/Documents/Obsidian Vault"
exec /usr/bin/env python3 /home/hermes/migrations/claude_dump_ingest.py
