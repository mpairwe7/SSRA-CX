#!/bin/sh
# Start the pinned CPU-only llama.cpp server for Orpheus-3B Multilingual Q4_K_M GGUF (ADR-039).
set -eu

server="${ORPHEUS_SERVER_BIN:-/opt/llama-cpp/llama-server}"
model="${ORPHEUS_MODEL_PATH:-/opt/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf}"
case "${ORPHEUS_THREADS:-auto}" in
  ''|auto) threads="$(nproc 2>/dev/null || echo 2)" ;;
  *) threads="${ORPHEUS_THREADS}" ;;
esac

if [ ! -s "$model" ]; then
  echo "ERROR: verified Orpheus TTS GGUF is missing or empty: $model" >&2
  exit 1
fi

echo "Starting Orpheus TTS llama-server: model=${ORPHEUS_MODEL:-ssra-sovereign/orpheus-3b-tts-multilingual} device=cpu threads=${threads} ctx=${ORPHEUS_MAX_MODEL_LEN:-1536} port=${ORPHEUS_LLAMA_PORT:-8005}" >&2
export LD_LIBRARY_PATH="${ORPHEUS_LD_LIBRARY_PATH:-${SUNFLOWER_LD_LIBRARY_PATH:-${LD_LIBRARY_PATH:-/opt/llama-cpp}}}"
# GGML_BACKEND_PATH expects a backend .so file, not a directory; clear directory values so
# llama-server auto-discovers the best CPU SIMD backend (AVX2/AVX-512) beside the binary.
if [ -z "${GGML_BACKEND_PATH:-}" ] || [ -d "${GGML_BACKEND_PATH}" ]; then
  unset GGML_BACKEND_PATH
fi
export OMP_WAIT_POLICY="${OMP_WAIT_POLICY:-PASSIVE}"
export GOMP_SPINCOUNT="${GOMP_SPINCOUNT:-0}"
set -- \
  --model "$model" \
  --alias "${ORPHEUS_MODEL:-ssra-sovereign/orpheus-3b-tts-multilingual}" \
  --host "${ORPHEUS_LLAMA_HOST:-127.0.0.1}" \
  --port "${ORPHEUS_LLAMA_PORT:-8005}" \
  --ctx-size "${ORPHEUS_MAX_MODEL_LEN:-1536}" \
  --threads "$threads" \
  --threads-batch "${ORPHEUS_BATCH_THREADS:-$threads}" \
  --threads-http "${ORPHEUS_HTTP_THREADS:-1}" \
  --poll "${ORPHEUS_POLL:-0}" \
  --batch-size "${ORPHEUS_BATCH_SIZE:-128}" \
  --ubatch-size "${ORPHEUS_UBATCH_SIZE:-64}" \
  --flash-attn "${ORPHEUS_FLASH_ATTN:-on}" \
  --cache-type-k "${ORPHEUS_KV_CACHE_TYPE:-q8_0}" \
  --cache-type-v "${ORPHEUS_KV_CACHE_TYPE:-q8_0}" \
  --cache-ram "${ORPHEUS_CACHE_RAM_MIB:-128}" \
  --cache-prompt \
  --cont-batching \
  --slot-prompt-similarity "${ORPHEUS_SLOT_PROMPT_SIMILARITY:-0.1}" \
  --parallel "${ORPHEUS_PARALLEL:-1}" \
  --cors-origins "${ORPHEUS_CORS_ORIGINS:-localhost}" \
  --no-cors-credentials \
  --no-webui
if [ -n "${ORPHEUS_API_KEY_FILE:-}" ]; then
  if [ ! -f "${ORPHEUS_API_KEY_FILE}" ] || [ ! -s "${ORPHEUS_API_KEY_FILE}" ]; then
    echo "ERROR: ORPHEUS_API_KEY_FILE is missing or empty: ${ORPHEUS_API_KEY_FILE}" >&2
    exit 1
  fi
  set -- "$@" --api-key-file "${ORPHEUS_API_KEY_FILE}"
fi
exec "$server" "$@"
