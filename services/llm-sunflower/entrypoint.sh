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

echo "Starting Sunflower TTT server: model=${SUNFLOWER_MODEL:-ssra-sovereign/sunflower-qwen3.5-9b} device=cpu threads=${threads} ctx=${SUNFLOWER_MAX_MODEL_LEN:-8192} poll=${SUNFLOWER_POLL:-0}" >&2
export LD_LIBRARY_PATH="${SUNFLOWER_LD_LIBRARY_PATH:-${LD_LIBRARY_PATH:-/opt/llama-cpp}}"
# GGML_BACKEND_PATH expects a backend .so file, not a directory; clear directory values so
# llama-server auto-discovers the best CPU SIMD backend (AVX2/AVX-512) beside the binary.
if [ -z "${GGML_BACKEND_PATH:-}" ] || [ -d "${GGML_BACKEND_PATH}" ]; then
  unset GGML_BACKEND_PATH
fi
# Avoid OpenMP active spin-wait contention when co-located with faster-whisper / ASGI on CPU.
export OMP_WAIT_POLICY="${OMP_WAIT_POLICY:-PASSIVE}"
export GOMP_SPINCOUNT="${GOMP_SPINCOUNT:-0}"
set -- \
  --model "$model" \
  --alias "${SUNFLOWER_MODEL:-ssra-sovereign/sunflower-qwen3.5-9b}" \
  --host "${SUNFLOWER_HOST:-0.0.0.0}" \
  --port "${SUNFLOWER_PORT:-8001}" \
  --ctx-size "${SUNFLOWER_MAX_MODEL_LEN:-8192}" \
  --threads "$threads" \
  --threads-batch "${SUNFLOWER_BATCH_THREADS:-$threads}" \
  --threads-http "${SUNFLOWER_HTTP_THREADS:-1}" \
  --poll "${SUNFLOWER_POLL:-0}" \
  --batch-size "${SUNFLOWER_BATCH_SIZE:-512}" \
  --ubatch-size "${SUNFLOWER_UBATCH_SIZE:-256}" \
  --flash-attn "${SUNFLOWER_FLASH_ATTN:-on}" \
  --cache-type-k "${SUNFLOWER_KV_CACHE_TYPE:-q8_0}" \
  --cache-type-v "${SUNFLOWER_KV_CACHE_TYPE:-q8_0}" \
  --cache-ram "${SUNFLOWER_CACHE_RAM_MIB:-512}" \
  --cache-prompt \
  --cont-batching \
  --slot-prompt-similarity "${SUNFLOWER_SLOT_PROMPT_SIMILARITY:-0.5}" \
  --parallel "${SUNFLOWER_PARALLEL:-1}" \
  --cors-origins "${SUNFLOWER_CORS_ORIGINS:-localhost}" \
  --no-cors-credentials \
  --no-webui \
  --jinja \
  --reasoning "${SUNFLOWER_REASONING:-off}"
if [ -n "${SUNFLOWER_API_KEY_FILE:-}" ]; then
  if [ ! -f "${SUNFLOWER_API_KEY_FILE}" ] || [ ! -s "${SUNFLOWER_API_KEY_FILE}" ]; then
    echo "ERROR: SUNFLOWER_API_KEY_FILE is missing or empty: ${SUNFLOWER_API_KEY_FILE}" >&2
    exit 1
  fi
  set -- "$@" --api-key-file "${SUNFLOWER_API_KEY_FILE}"
fi
exec "$server" "$@"
