#!/bin/sh
# Start the pinned CPU-only llama.cpp server for the local Sunflower GGUF.
set -eu

server="${SUNFLOWER_SERVER_BIN:-/app/llama-server}"
model="${SUNFLOWER_MODEL_PATH:-/models/Sunflower-Qwen3.5-9B-Q4_K_M.gguf}"
case "${SUNFLOWER_THREADS:-auto}" in
  ''|auto) threads="$(nproc)" ;;
  *) threads="${SUNFLOWER_THREADS}" ;;
esac

if [ ! -s "$model" ]; then
  echo "ERROR: verified Sunflower GGUF is missing or empty: $model" >&2
  exit 1
fi

echo "Starting Sunflower TTT server: model=${SUNFLOWER_MODEL:-ssra-sovereign/sunflower-qwen3.5-9b} device=cpu threads=${threads}" >&2
export LD_LIBRARY_PATH="${SUNFLOWER_LD_LIBRARY_PATH:-${LD_LIBRARY_PATH:-/opt/llama-cpp}}"
export GGML_BACKEND_PATH="${GGML_BACKEND_PATH:-/opt/llama-cpp}"
exec "$server" \
  --model "$model" \
  --alias "${SUNFLOWER_MODEL:-ssra-sovereign/sunflower-qwen3.5-9b}" \
  --host "${SUNFLOWER_HOST:-0.0.0.0}" \
  --port "${SUNFLOWER_PORT:-8001}" \
  --ctx-size "${SUNFLOWER_MAX_MODEL_LEN:-8192}" \
  --threads "$threads" \
  --threads-batch "${SUNFLOWER_BATCH_THREADS:-$threads}" \
  --parallel "${SUNFLOWER_PARALLEL:-1}" \
  --no-webui \
  --jinja \
  --reasoning "${SUNFLOWER_REASONING:-off}"
