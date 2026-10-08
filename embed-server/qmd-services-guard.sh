#!/usr/bin/env bash
# Guard: ensure qmd embedding + MCP services are running. Run from cron every
# minute — health-check first so this is a no-op when healthy.
export OBSIDIAN_VAULT_PATH="/home/hermes/Documents/Obsidian Vault"

# 1) Embeddings API (OpenAI-compatible, backs qmd CLI + any other client)
if ! curl -sf -m 3 http://localhost:8010/health >/dev/null 2>&1; then
    setsid nohup node /home/hermes/apps/qmd-embed-server/server.mjs \
        >> /home/hermes/apps/qmd-embed-server/server.log 2>&1 &
fi

# 2) MCP HTTP retrieval server (shared, long-lived; avoids model reloads)
if ! curl -sf -m 3 http://localhost:8181/health >/dev/null 2>&1; then
    export QMD_EMBED_API_BASE_URL="http://localhost:8010/v1"
    export QMD_EMBED_API_KEY="local"
    export QMD_EMBED_MODEL="hf:ggml-org/embeddinggemma-2-GGUF/embeddinggemma-2-Q8_0.gguf"
    export QMD_ENABLE_LOCAL_MODELS="0"
    setsid nohup /home/hermes/apps/qmd-fork/bin/qmd mcp --http \
        >> /home/hermes/apps/qmd-embed-server/mcp.log 2>&1 &
fi
