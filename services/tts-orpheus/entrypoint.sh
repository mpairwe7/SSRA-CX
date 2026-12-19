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

echo "Starting Orpheus TTS llama-server: model=${ORPHEUS_MODEL:-ssra-sovereign/orpheus-3b-tts-multilingual} device=cpu threads=${threads} ctx=${ORPHEUS_MAX_MODEL_LEN:-2048} port=${ORPHEUS_LLAMA_PORT:-8005}" >&2
export LD_LIBRARY_PATH="${ORPHEUS_LD_LIBRARY_PATH:-${SUNFLOWER_LD_LIBRARY_PATH:-${LD_LIBRARY_PATH:-/opt/llama-cpp}}}"
export GGML_BACKEND_PATH="${GGML_BACKEND_PATH:-/opt/llama-cpp}"
export OMP_WAIT_POLICY="${OMP_WAIT_POLICY:-PASSIVE}"
export GOMP_SPINCOUNT="${GOMP_SPINCOUNT:-0}"
exec "$server" \
  --model "$model" \
  --alias "${ORPHEUS_MODEL:-ssra-sovereign/orpheus-3b-tts-multilingual}" \
  --host "${ORPHEUS_LLAMA_HOST:-127.0.0.1}" \
  --port "${ORPHEUS_LLAMA_PORT:-8005}" \
  --ctx-size "${ORPHEUS_MAX_MODEL_LEN:-2048}" \
  --threads "$threads" \
  --threads-batch "${ORPHEUS_BATCH_THREADS:-$threads}" \
  --threads-http "${ORPHEUS_HTTP_THREADS:-1}" \
  --poll "${ORPHEUS_POLL:-0}" \
  --batch-size "${ORPHEUS_BATCH_SIZE:-256}" \
  --ubatch-size "${ORPHEUS_UBATCH_SIZE:-128}" \
  --flash-attn "${ORPHEUS_FLASH_ATTN:-on}" \
  --cache-type-k "${ORPHEUS_KV_CACHE_TYPE:-q8_0}" \
  --cache-type-v "${ORPHEUS_KV_CACHE_TYPE:-q8_0}" \
  --cache-ram "${ORPHEUS_CACHE_RAM_MIB:-64}" \
  --parallel "${ORPHEUS_PARALLEL:-1}" \
  --no-webui
