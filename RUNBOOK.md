# Ternary Bonsai 2 27B — local exploration notes

Model: https://huggingface.co/prism-ml/Ternary-Bonsai-2-27B-gguf
Whitepaper: `docs/bonsai-2-27b-whitepaper.pdf` (downloaded 2026-09-18)
Released: 2026-09-17 (Apache 2.0)

## What it is

- Qwen3.8-27B (hybrid attention: ~75% linear-attention layers, ~25% full
  attention, 262K context, optional vision tower) with almost every language
  weight forced to {-1, 0, +1} plus one FP16 scale per 128 weights.
- Effective 1.72 bits/weight. Only 0.0976% of params (26.2M — the
  linear-attention state path and norms) are kept in full precision.
- Weights live in a fixed rotated basis: blockwise Walsh-Hadamard (block 1024)
  with fixed sign flips. At inference every activation gets a Hadamard
  transform before each matmul. That is why stock llama.cpp can't run it —
  the fork adds the activation-side Hadamard kernel and the two packings.
- Two GGUF packings of the *same* weights:
  | Pack   | bpw  | Size    | Notes |
  |--------|------|---------|-------|
  | PTQ1_0 | 1.76 | 5.93 GB | dense trit packing; unpack costs ALU; faster on Ada/L4, slower on Blackwell/Hopper/Apple |
  | PQ2_0  | 2.16 | 7.25 GB | 2-bit slots; cheaper unpack; faster on Blackwell (5090: 142 vs 134 tok/s) |
- Vision tower is separate: `mmproj` Q8_0 container (0.63 GB), only needed for
  images/PDFs.
- **Not stated anywhere**: how the ternary weights were obtained (PTQ vs
  QAT/distillation, what data, how much compute). Treat the compression
  method as proprietary/black-box.

## Accuracy claims — read carefully

All numbers are PrismML's own (EvalScope + vLLM on H100, thinking mode,
reasoning effort `xhigh`). No independent replication yet.

Headline: 83.9 avg over 20 benchmarks vs 85.4 for FP16 Qwen3.8-27B = "98.2%".

Where it actually loses (xhigh, Table 10 of whitepaper):
| Benchmark            | FP16  | Ternary | Δ     |
|----------------------|-------|---------|-------|
| GPQA Diamond         | 90.51 | 85.76   | -4.8  |
| MMLU-Redux           | 91.46 | 89.09   | -2.4  |
| BigCodeBench         | 61.49 | 58.07   | -3.4  |
| OCR Bench v2         | 60.99 | 56.88   | -4.1  |
| OmniDocBench         | 92.46 | 89.13   | -3.3  |
| RealWorldQA          | 83.40 | 80.13   | -3.3  |
| Terminal-Bench 2.1   | 69.7  | 52.8    | -16.9 |
| SWE-bench Verified   | 80.6  | 60.8    | -19.8 |

Where it holds or wins: GSM8K, MATH-500, AIME25/26, HumanEval+, MBPP+,
LiveCodeBench, IFEval, IFBench (74.0 vs 71.0).

Key takeaways:
- Math/short-form coding are ~lossless. Knowledge recall, long-horizon
  agentic work, and vision degrade. Long-horizon agentic coding keeps only
  ~75% of FP16 — the whitepaper says this, the marketing page does not.
- At `medium` reasoning effort the gap widens: 79.3 vs 82.6 (Table 11), and
  AIME26 drops 87.9 → 80.4, τ²-Bench 79.5 → 70.9. The "98.2%" only holds at
  `xhigh` with 81,920-token generation budgets. Real usage on a laptop at
  medium effort will feel further from FP16 than the headline suggests.
- Community anecdotes (HN) report looping / loss of coherence on complex
  tasks. An earlier r/LocalLLaMA Terminal-Bench run of the *previous*
  Ternary Bonsai 27B on an 8 GB GPU scored 7.9%, below a 4-bit 9B model.
  That was the old release; Bonsai 2 claims big agentic gains, but nobody
  outside PrismML has verified it yet.
- Comparison to Q4_K_XL (~17.6 GB) is the interesting one: "within 0.4
  points at one-third the footprint". That, not the FP16 comparison, is
  the practical question — on a 16 GB card you'd otherwise run Q4 with tight
  KV headroom or drop to a smaller model.

## This machine

- RTX 5070 Ti, 16 GB VRAM, Blackwell (sm_120), driver 610.74 via WSL2
- CUDA toolkit 12.8 at /usr/local/cuda-12.8 (matches the prebuilt
  `linux-cuda-12.8-x64` release exactly)
- Ryzen 9 9900X (10 threads visible to WSL, AVX-512 VNNI), 54 GB RAM
- cmake 3.28, gcc, git, `hf` CLI all present; ollama installed but
  **cannot** run these files (stock ggml lacks PQ2_0/Hadamard)

Recommendation: **PQ2_0** (7.25 GB). Blackwell favors it, and it leaves ~8 GB
for KV cache. Full 262K context won't fit at f16 KV; 32K–64K is comfortable.
With `BONSAI_KV4=1` (4-bit KV) you can push much further.

## Fastest path: Bonsai-demo scripts

```bash
cd ~/projects/bonsai_llm
git clone https://github.com/PrismML-Eng/Bonsai-demo.git
cd Bonsai-demo
BONSAI_OPENWEBUI=0 BONSAI_CODE_INTERPRETER=0 ./setup.sh   # installs uv, downloads model + prebuilt fork binary
./scripts/run_llama.sh -p "What is 17 * 23?"               # single query
./scripts/start_llama_server.sh                            # OpenAI-compatible server on :8080
```

Useful env vars (full list in `Bonsai-demo/environment_variables.md`):
`BONSAI_MODEL=27B` `BONSAI_FAMILY=bonsai2` `BONSAI_NGL=99` `BONSAI_CTX=32768`
`BONSAI_KV4=1` `BONSAI_SPECULATIVE=1`

## Manual path: build the fork yourself (recommended on Blackwell)

The prebuilt binary may not include sm_120 SASS (it might JIT from PTX, or it
might refuse). Building with the arch pinned avoids the guesswork:

```bash
cd ~/projects/bonsai_llm
git clone -b prism https://github.com/PrismML-Eng/llama.cpp.git
cd llama.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON \
      -DCMAKE_CUDA_ARCHITECTURES=120 -DCMAKE_CUDA_COMPILER=/usr/local/cuda-12.8/bin/nvcc
cmake --build build --config Release -j 8 --target llama-cli llama-server llama-bench
```

Branch notes from the fork README: use `prism` (= `prism-v7`); `prism-v6` is
stale; `prism-v5` is frozen for old-format Q2_0 files. Do not mix the fork's
`libggml-*` with a stock llama.cpp install.

Download:

```bash
cd ~/projects/bonsai_llm
hf download prism-ml/Ternary-Bonsai-2-27B-gguf Ternary-Bonsai-2-27B-PQ2_0.gguf --local-dir models
# optional, for images/PDFs:
hf download prism-ml/Ternary-Bonsai-2-27B-gguf --include "*mmproj*" --local-dir models
```

Run:

```bash
B=~/projects/bonsai_llm/llama.cpp/build/bin
M=~/projects/bonsai_llm/models/Ternary-Bonsai-2-27B-PQ2_0.gguf

# one-shot, thinking-mode sampling
$B/llama-cli -m $M -ngl 99 -fa on -c 32768 \
  --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0 \
  -p "Prove that sqrt(2) is irrational." -n 2048

# server (OpenAI-compatible at http://localhost:8080/v1)
$B/llama-server -m $M -ngl 99 -fa on -c 32768 --port 8080 --jinja

# with vision
$B/llama-server -m $M --mmproj ~/projects/bonsai_llm/models/<mmproj file> -ngl 99 -fa on -c 32768 --port 8080 --jinja

# benchmark tg128/pp512 to compare against the whitepaper's 4090 row (90.9 / 3134)
$B/llama-bench -m $M -ngl 99 -fa 1 -p 512 -n 128
```

`-fa on` is **required** — it's what enables the Hadamard activation runtime
in this fork, not just flash attention.

Sampling from the model card:
- Thinking: temp 1.0, top_p 0.95, top_k 20, min_p 0
- Instruct (no thinking): temp 0.7, top_p 0.80, top_k 20, min_p 0
- Reasoning effort: `xhigh` or `medium` (low doesn't reduce thinking).

## Status (2026-09-18) — running

Built the `prism` fork for sm_120, downloaded PQ2_0 + both mmproj files.
Everything lives in this directory:

```
bonsai_llm/
├── serve.sh          # launch llama-server (vision + xhigh default, 128K ctx, q8_0 KV)
├── setup.sh          # reproducible clone/build/download (idempotent)
├── pi/models.json    # pi provider entry (merge into ~/.pi/agent/models.json)
├── llama.cpp/        # (gitignored) PrismML fork, branch prism, built with CUDA arch 120
├── models/           # (gitignored) PQ2_0 (7.2 GB), mmproj Q8_0 (0.63 GB), mmproj BF16 (0.93 GB)
├── Bonsai-demo/      # (gitignored) upstream scripts/docs for reference
└── docs/             # whitepaper
```

Build time on this box: ~10 min (CUDA kernels dominate). Download: ~5 min.

Measured on the 5070 Ti (`llama-bench -ngl 99 -fa 1`):
| test  | tok/s        | whitepaper 4090 | whitepaper L4 |
|-------|--------------|-----------------|---------------|
| tg128 | 83.4 ± 0.4   | 90.9            | 29.7          |
| pp512 | 1974 ± 74    | 3134            | 778           |

VRAM by context (mmproj on GPU, measured):
| ctx  | KV type | KV size | total VRAM | notes |
|------|---------|---------|------------|-------|
| 32K  | f16     | 2.0 GB  | 11.9 GB    | |
| 128K | f16     | 8.0 GB  | 15.97 GB   | too tight, don't |
| 128K | q8_0    | 4.3 GB  | 14.2 GB (14.4 peak w/ vision) | **current default** |

KV is only 16 of 64 layers (the full-attention ones; the other 48 are
linear-attention with a fixed 600 MB recurrent state), so it's 64 KB/token at
f16 — small for a 27B. Vision verified
(bar chart: all values, title and a serial number read correctly, 334 prompt
tokens for a 640x400 PNG).

### Serving

```bash
./serve.sh                        # 128K ctx, q8_0 KV — http://127.0.0.1:8080 (web UI + /v1 API)
CTX=65536 KV=f16 ./serve.sh       # shorter ctx, full-precision KV
KV4=1 ./serve.sh                  # q4_0 KV (smallest)
./serve.sh --reasoning-effort medium
# detached:
(setsid nohup ./serve.sh > /tmp/bonsai-server.log 2>&1 &)
pkill -x llama-server             # stop (not -f: that matches your own shell)
```

`--reasoning-effort xhigh` sets the chat-template default; the OpenAI
`reasoning_effort` request field overrides it per call. The Qwen3.8 template
accepts **only `xhigh`, `medium`, `low`** — anything else (e.g. `high`) is a
500 from the server. `none` disables thinking.

### pi (local harness)

Provider `bonsai` is in `~/.pi/agent/models.json` (copy in `pi/models.json`;
model `bonsai-2-27b`, text+image, reasoning on). It includes a `thinkingLevelMap` because pi
clamps `xhigh` → `high` unless the map defines `xhigh`, and `high` is
rejected by the template:

```
off→none  minimal/low→low  medium→medium  high/xhigh/max→xhigh
```

```bash
pi --provider bonsai --model bonsai-2-27b --thinking xhigh          # interactive
pi --provider bonsai --model bonsai-2-27b --thinking xhigh -p "..."  # one-shot
```

Inside pi, `/thinking` or the thinking picker cycles effort; `--model bonsai/bonsai-2-27b:xhigh`
also works.

**Context overflow gotcha.** pi auto-compacts when its *estimated* tokens
exceed `contextWindow - reserveTokens` (16384 default). If `contextWindow`
equals the server's `-c`, one big tool result can jump straight past the
server limit; the compaction request then also exceeds it and pi gives up
("Context overflow recovery failed after one compact-and-retry"). Fix: declare
`contextWindow` well below the server's. Current: server 131072, pi 100000 →
compaction at ~84K with ~44K slack. If you change `CTX`, keep pi's window
~25% lower.

## Things worth measuring here

1. ~~PQ2_0 bench~~ done (above). Still worth downloading PTQ1_0 (5.93 GB) to
   compare — the whitepaper says it's slower on Blackwell, but by how much here?
2. VRAM at `-c 32768` / `65536` with f16 KV vs `-ctk q4_0 -ctv q4_0`.
3. Something agentic and long: point an agent harness (aider, opencode, etc.)
   at the server and see whether it loops. That's where the HN complaints and
   the SWE-bench gap live.
4. A few GPQA-style knowledge questions vs. a Q4 quant of a smaller model
   that fits the same VRAM — that's the real trade-off on this card.
5. Reasoning effort medium vs xhigh on the same prompt: token count and
   wall time, since medium is what you'd realistically use interactively.

## Other ways to run

- MLX (Apple Silicon only): `prism-ml/Ternary-Bonsai-2-27B-mlx-2bit`, fork at
  github.com/PrismML-Eng/mlx branch `prism`.
- Vulkan / ROCm: same fork, `-DGGML_VULKAN=ON` / `-DGGML_HIP=ON`.
- Hosted: Together AI serves it (together.ai/models/prism-ml-ternary-bonsai-27b).
- LM Studio / Jan / Ollama: model card lists them, but the demo repo's
  "upstream status" says Bonsai 2 needs the fork (Hadamard not upstream).
  Assume those only work once they ship the fork's ggml, or via a custom
  llama-server backend. Don't expect `ollama pull` to work today.

## Links

- Demo/setup repo: https://github.com/PrismML-Eng/Bonsai-demo
- llama.cpp fork: https://github.com/PrismML-Eng/llama.cpp (release prism-b10687-5d80cff, 2026-09-17)
- Announcement: https://prismml.com/news/bonsai-2-27b
- Skeptical write-up: https://byteiota.com/bonsai-2-27b-prismml-compressed-model/
- Community: https://discord.gg/prismml
