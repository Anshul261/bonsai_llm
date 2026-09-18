#!/bin/sh
# Reproduce the local build: PrismML llama.cpp fork (CUDA, sm_120) + model files.
# Idempotent: skips steps whose outputs already exist.
#
#   ./setup.sh                    # build + download PQ2_0 + mmproj
#   CUDA_ARCH=89 ./setup.sh       # other GPU (89 = Ada, 86 = Ampere, 120 = Blackwell)
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
CUDA_ARCH="${CUDA_ARCH:-120}"
NVCC="${NVCC:-/usr/local/cuda-12.8/bin/nvcc}"
JOBS="${JOBS:-8}"

if [ ! -d "$ROOT/llama.cpp" ]; then
  git clone -b prism --depth 1 https://github.com/PrismML-Eng/llama.cpp.git "$ROOT/llama.cpp"
fi
if [ ! -x "$ROOT/llama.cpp/build/bin/llama-server" ]; then
  cmake -S "$ROOT/llama.cpp" -B "$ROOT/llama.cpp/build" -DCMAKE_BUILD_TYPE=Release \
    -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="$CUDA_ARCH" -DCMAKE_CUDA_COMPILER="$NVCC" \
    -DLLAMA_CURL=OFF
  cmake --build "$ROOT/llama.cpp/build" --config Release -j "$JOBS" \
    --target llama-cli llama-server llama-bench llama-mtmd-cli
fi

if [ ! -d "$ROOT/Bonsai-demo" ]; then
  git clone --depth 1 https://github.com/PrismML-Eng/Bonsai-demo.git "$ROOT/Bonsai-demo"
fi

hf download prism-ml/Ternary-Bonsai-2-27B-gguf \
  --include "Ternary-Bonsai-2-27B-PQ2_0.gguf" --include "*mmproj*" \
  --local-dir "$ROOT/models"

echo
echo "done. next:  ./serve.sh"
