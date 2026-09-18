#!/bin/sh
# Serve Ternary Bonsai 2 27B (PQ2_0) with vision on the 5070 Ti.
# OpenAI-compatible API at http://127.0.0.1:8080/v1, web UI at http://127.0.0.1:8080
#
#   ./serve.sh                 # defaults: 128K ctx, q8_0 KV, xhigh reasoning
#   CTX=65536 KV=f16 ./serve.sh   # smaller ctx, full-precision KV
#   KV4=1 ./serve.sh              # q4_0 KV cache (smallest)
#   ./serve.sh --reasoning-effort medium   # any extra llama-server flags pass through
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
BIN="$ROOT/llama.cpp/build/bin"
MODEL="$ROOT/models/Ternary-Bonsai-2-27B-PQ2_0.gguf"
MMPROJ="$(ls "$ROOT"/models/*mmproj*Q8*.gguf 2>/dev/null | head -1)"
[ -n "$MMPROJ" ] || MMPROJ="$(ls "$ROOT"/models/*mmproj*.gguf 2>/dev/null | head -1)"

CTX="${CTX:-131072}"
PORT="${PORT:-8080}"
KV="${KV:-q8_0}"
KV_ARGS=""
# KV cache precision: KV=q8_0 (default, near-lossless, half of f16) | f16 | q4_0
[ -n "${KV:-}" ] && [ "$KV" != "f16" ] && KV_ARGS="--cache-type-k $KV --cache-type-v $KV"
[ "${KV4:-0}" = "1" ] && KV_ARGS="--cache-type-k q4_0 --cache-type-v q4_0"

echo "model:  $MODEL"
echo "mmproj: ${MMPROJ:-<none, vision disabled>}"
echo "ctx:    $CTX   port: $PORT   kv: $KV${KV4:+ (KV4=1 -> q4_0)}"

export LD_LIBRARY_PATH="$BIN${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
# shellcheck disable=SC2086
exec "$BIN/llama-server" -m "$MODEL" \
  --host 127.0.0.1 --port "$PORT" \
  -ngl 99 -fa on -c "$CTX" \
  --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0 \
  --jinja --reasoning-effort xhigh \
  ${MMPROJ:+--mmproj "$MMPROJ"} \
  $KV_ARGS \
  --alias bonsai-2-27b \
  "$@"
