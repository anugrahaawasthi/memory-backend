# Building llama.cpp b11512 for node-llama-cpp (EmbeddingGemma 2)

`gemma-embedding2` support merged upstream 2026-10-06
(ggml-org/llama.cpp #30054, commit 4fbc76d). The npm-prebuilt node-llama-cpp
3.22.1 ships llama.cpp v0.5.0 (b8390), which predates it and fails with
`unknown model architecture: 'gemma-embedding2'`. No npm release bundles a
post-merge binary yet, so we build locally.

## 1. Toolchain (no root needed)

```bash
# cmake (npm 'cmake' package is ancient 2.8; use Kitware binary)
curl -sL -o /tmp/cmake.tar.gz https://github.com/Kitware/CMake/releases/download/v3.31.6/cmake-3.31.6-linux-x86_64.tar.gz
tar -xzf /tmp/cmake.tar.gz -C ~/.local/opt/
ln -sf ~/.local/opt/cmake-3.31.6-linux-x86_64/bin/cmake ~/.local/bin/cmake
npm install -g --prefix ~/.local ninja   # ninja from npm works
```

## 2. Source download

```bash
cd node_modules/node-llama-cpp
./node_modules/.bin/node-llama-cpp source download --release b11512 --gpu false --skipBuild
# → vendors into llama/llama.cpp (a git clone at tag b11512)
```

## 3. Addon build (with API-drift patches)

The vendored addon lags llama.cpp's API. Patches applied (see git history in
the fork repo for exact diffs):

1. **`addon/AddonContext.cpp`** — `common_batch_add()` was removed; replace
   both call sites with direct llama_batch field writes (`token[idx]`,
   `pos[idx]`, `n_seq_id[idx]`, `seq_id[idx][0]`, `logits[idx]`,
   `n_tokens++`). Also `cpu_get_num_math()` → `common_cpu_get_num_math()`
   (sed across addon .cpp).
2. **`addon/AddonModel.cpp`** — `use_mmap/use_mlock/use_direct_io` params
   folded into a single `load_mode` enum; map the option flags onto
   `LLAMA_LOAD_MODE_*` values.
3. **`addon/AddonSampler.cpp`** — `llama_sampler_init_penalties` gained a
   leading `n_vocab` arg (pass 0); `llama_sampler_init_dry` lost the
   `n_ctx_train` arg (drop it).
4. **`llama/CMakeLists.txt`** — link target renamed: `common` → `llama-common`.

Build (bypass the Vulkan-detection rebuild loop by hiding ninja and letting
cmake-js fall back to Unix Makefiles; Ninja + FindOpenMP try_compile fails):

```bash
mv ~/.local/bin/ninja ~/.local/bin/ninja.bak
npm run -s cmake-js-llama -- compile --log-level error --config Release \
  --arch=x64 --out localBuilds/linux-x64-release-b11512 \
  --runtime-version=$(node -p process.versions.node) \
  --CDGGML_BUILD_NUMBER=1 --CDCMAKE_CONFIGURATION_TYPES=Release \
  --CDNLC_CURRENT_PLATFORM=linux-x64 --CDNLC_TARGET_PLATFORM=linux-x64 \
  --CDNLC_VARIANT=b11512 --CDGGML_METAL=OFF --CDGGML_CCACHE=OFF \
  --CDLLAMA_CURL=OFF --CDLLAMA_HTTPLIB=OFF --CDLLAMA_BUILD_BORINGSSL=OFF \
  --CDLLAMA_OPENSSL=OFF --CDGGML_VULKAN=OFF
mv ~/.local/bin/ninja.bak ~/.local/bin/ninja
```

Mark the build consumable (three files + lastBuild pointer):

```bash
B=llama/localBuilds/linux-x64-release-b11512
cat > $B/Release/_nlcBuildMetadata.json <<EOF
{"buildOptions":{"customCmakeOptions":{},"progressLogs":false,"platform":"linux",
"platformInfo":{"name":"Debian","version":"13"},"arch":"x64","gpu":false,
"llamaCpp":{"repo":"ggml-org/llama.cpp","release":"b11512"}}}
EOF
touch $B/buildDone.status
echo '{"folderName": "linux-x64-release-b11512"}' > llama/localBuilds/lastBuild.json
```

## 4. Load order

node-llama-cpp resolves a local build via `getLlama("lastBuild")` → reads
`lastBuild.json` → `Release/llama-addon.node` + metadata + `buildDone.status`.
The fork's `src/llm.ts` `ensureLlama()` now tries `getLlama("lastBuild")`
first and falls back to the npm prebuilt resolution. Embed server restart
after building.

## 5. Notes

- The GGUF exposes **512-dim** vectors (MRL truncation), not the 768 native
  figure. Everything (index + queries) must use the same model — the env
  contract enforces this.
- Prompt format is identical to EmbeddingGemma 1; qmd's
  `formatQueryForEmbedding`/`formatDocForEmbedding` need no changes.
- Old vectors are invalid after a model switch; run a full re-embed
  (`qmd embed` picks up only missing hashes, but a model change means *all*
  hashes are missing).
