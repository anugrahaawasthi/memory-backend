#!/usr/bin/env node
/**
 * qmd-embed-server — OpenAI-compatible /v1/embeddings endpoint backed by the
 * qmd fork's local GGUF embedding stack (node-llama-cpp, CPU or GPU).
 *
 * Modular by design: qmd clients point QMD_EMBED_API_BASE_URL here today, or
 * at any other OpenAI-compatible server (vLLM on the GPU box, NIM, Ollama)
 * tomorrow — no code change, one env var.
 *
 * Endpoints:
 *   POST /v1/embeddings   { model?, input: string | string[] }  (input must be <= context)
 *   GET  /health
 *
 * Env:
 *   EMBED_MODEL       hf: URI or .gguf path (default: embeddinggemma-300M Q8_0)
 *   PORT              default 8010
 *   QMD_ENABLE_LOCAL_MODELS=1 and QMD_LLAMA_GPU=false are set internally.
 */
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { LlamaCpp } from "../qmd-fork/dist/llm.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = parseInt(process.env.PORT || "8010", 10);
const MODEL = process.env.EMBED_MODEL || "hf:ggml-org/embeddinggemma-300M-GGUF/embeddinggemma-300M-Q8_0.gguf";

process.env.QMD_ENABLE_LOCAL_MODELS = "1";
process.env.QMD_LLAMA_GPU = process.env.QMD_LLAMA_GPU || "false";

const llm = new LlamaCpp({ embedModel: MODEL });

let ready = false;
llm.embedBatch(["warmup"]).then(() => {
  ready = true;
  console.log(`[embed-server] model ready: ${MODEL}`);
}).catch((err) => {
  console.error("[embed-server] warmup failed:", err.message);
  process.exit(1);
});

function json(res, code, body) {
  const data = JSON.stringify(body);
  res.writeHead(code, { "Content-Type": "application/json" });
  res.end(data);
}

const server = http.createServer(async (req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    return json(res, 200, { ok: true, ready, model: MODEL });
  }
  if (req.method !== "POST" || !req.url.startsWith("/v1/embeddings")) {
    return json(res, 404, { error: { message: "not found" } });
  }
  if (!ready) return json(res, 503, { error: { message: "model warming up" } });

  let body = "";
  req.on("data", (c) => { body += c; if (body.length > 32e6) req.destroy(); });
  req.on("end", async () => {
    try {
      const parsed = JSON.parse(body || "{}");
      const input = Array.isArray(parsed.input) ? parsed.input : [parsed.input];
      if (!input.length || input.some((t) => typeof t !== "string")) {
        return json(res, 400, { error: { message: "input must be a string or string[]" } });
      }
      const t0 = Date.now();
      const results = await llm.embedBatch(input);
      const data = results.map((r, i) =>
        r ? { object: "embedding", index: i, embedding: r.embedding }
          : { object: "embedding", index: i, embedding: null });
      console.error(`[embed-server] ${input.length} input(s) in ${Date.now() - t0}ms`);
      return json(res, 200, { object: "list", model: MODEL, data, usage: { prompt_tokens: 0, total_tokens: 0 } });
    } catch (err) {
      console.error("[embed-server] error:", err.message);
      return json(res, 500, { error: { message: err.message } });
    }
  });
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`[embed-server] listening on :${PORT} (model: ${MODEL})`);
});
