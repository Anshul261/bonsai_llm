# bonsai_llm

Local setup for [Ternary Bonsai 2 27B](https://huggingface.co/prism-ml/Ternary-Bonsai-2-27B-gguf)
(PrismML's 1.72-bit ternary compression of Qwen3.8-27B) on an RTX 5070 Ti,
served through llama.cpp with vision, and driven by [pi](https://github.com/badlogic/pi-mono)
for agentic testing.

**[RUNBOOK.md](RUNBOOK.md)** has everything: what the model is, what the
accuracy claims do and don't say, measured numbers, serving details, and the
gotchas hit along the way.

## Quick start

```bash
./setup.sh      # clone + build the PrismML llama.cpp fork (CUDA sm_120), download PQ2_0 + mmproj (~8 GB)
./serve.sh      # llama-server on http://127.0.0.1:8080 — 128K ctx, q8_0 KV, vision, xhigh reasoning
```

Then in pi (merge `pi/models.json` into `~/.pi/agent/models.json` first):

```bash
pi --provider bonsai --model bonsai-2-27b --thinking xhigh
```

## Layout

```
serve.sh        launch llama-server (env: CTX, KV, KV4, PORT; extra flags pass through)
setup.sh        reproducible build + download (idempotent)
pi/models.json  pi provider entry for this server
RUNBOOK.md      research notes, measurements, gotchas
docs/           whitepaper PDF
models/         (ignored) PQ2_0 GGUF + mmproj files
llama.cpp/      (ignored) PrismML fork, branch prism, built for sm_120
Bonsai-demo/    (ignored) upstream demo repo, for reference
```

## Numbers on this machine

| | |
|---|---|
| Decode / prefill | 83.4 tok/s / 1,974 tok/s (`llama-bench`, PQ2_0, `-fa 1`) |
| VRAM, 128K ctx, q8_0 KV, vision loaded | 14.2 GB (14.4 GB peak) of 16.3 GB |
| VRAM, 32K ctx, f16 KV | 11.9 GB |

## Three things that will bite you

1. Stock llama.cpp / Ollama / LM Studio cannot load these files. The fork's
   `-fa on` enables the Hadamard activation runtime; it's required.
2. The chat template accepts `reasoning_effort` of only `xhigh`, `medium`,
   `low` (or `none`). `high` is a 500. pi silently clamps `xhigh`→`high`
   unless the model entry has a `thinkingLevelMap` — `pi/models.json` has one.
3. Declare pi's `contextWindow` ~25% below the server's `-c`, or one large
   tool result can overshoot the server limit before pi's auto-compaction
   fires, and the compaction request itself then fails.

## Scenario evaluations

[tests/README.md](tests/README.md) documents the sequential support-chat,
invoice/CRM extraction, and triage evaluations. They compare **medium and xhigh**
with audited production-shaped inputs, evaluator-only gold labels, and recorded
quality, completion, and latency measurements.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tests/evaluate.py --output tests/results/my-run --repeats 2
```

[Measured performance and issue report](tests/PERFORMANCE_REPORT.md): 220 sequential case runs, including the quality-based early stop of medium.
