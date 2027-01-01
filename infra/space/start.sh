#!/bin/sh
# Hugging Face Space entrypoint (ADR-0031, ADR-0032): API (:8000), agent runtime (:8001), web BFF
# (:7860) and, unless SSRA_SUNFLOWER_ENABLED=0, the CPU Sunflower GGUF text model (:8002) behind
# the governed agentgateway LLM route (:8090), plus, unless SSRA_ASR_ENABLED=0, the primary CPU
# speech-to-text server (Sunbird faster-whisper, :8003). All internal ports bind to loopback only.
# The API, the runtime and the web BFF are all required: if one exits, everything stops with an error,
# because the web port alone would keep the Space "healthy" while every question fails. The models load
# in the background and may take several minutes on CPU; their failure never stops the app.
# With SSRA_DOCUMENT_READING=on the reader of documents runs too (:8007, ADR-059).
set -u

# CPU budget (cpu-basic has 2 vCPUs, cpu-upgrade 8). Only the model servers get multi-threaded
# BLAS/OpenMP pools; the API, runtime, gateway and web processes are pinned to one math thread so
# they never compete with inference for cores (oversubscription is the main CPU slowdown).
# Passive OpenMP wait policy prevents libgomp spin-wait starvation between llama.cpp and faster-whisper.
export OMP_WAIT_POLICY="${OMP_WAIT_POLICY:-PASSIVE}"
export GOMP_SPINCOUNT="${GOMP_SPINCOUNT:-0}"
NPROC="$(nproc 2>/dev/null || echo 2)"
case "${SSRA_ASR_CPU_THREADS:-auto}" in
  ''|auto) ASR_THREADS=$(( NPROC < 4 ? NPROC : 4 )) ;;
  *) ASR_THREADS="${SSRA_ASR_CPU_THREADS}" ;;
esac
SINGLE="OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 OMP_WAIT_POLICY=PASSIVE GOMP_SPINCOUNT=0"
# shellcheck disable=SC2086 # ${SINGLE} below is intentionally split into env assignments
echo "CPU budget: ${NPROC} vCPU(s); ASR threads=${ASR_THREADS} beam=${SSRA_ASR_BEAM_SIZE:-auto}; text model threads=${SUNFLOWER_THREADS:-${NPROC}} ctx=${SUNFLOWER_MAX_MODEL_LEN:-2048}" >&2

mint_ephemeral_key_file() {
  template="$1"
  explicit_key="${2:-}"
  created="$(umask 077 && mktemp "$template")" || return 1
  if [ -n "$explicit_key" ]; then
    if ! printf '%s\n' "$explicit_key" > "$created"; then
      rm -f "$created" 2>/dev/null || true
      return 1
    fi
  else
    if ! python3 -c 'import secrets; print(secrets.token_hex(32))' > "$created"; then
      rm -f "$created" 2>/dev/null || true
      return 1
    fi
  fi
  printf '%s\n' "$created"
}

# Reading of documents for the evaluation in the R&D demo (ADR-059). The core API may only ask the
# gateway, and the gateway the reader, each with a key that lasts until the container stops.
READER_PYTHON=/opt/reader-venv/bin/python
READER_MODELS=/opt/models/documents
READER_LOCK=/app/libs/ssra_documents/src/ssra_documents/models.lock.json
READER_PID=""
READER_KEY_FILE=""
DOCUMENT_KEY_FILE=""
# Each service prefers a key that is set directly, and then they would not all have the same one.
unset SSRA_DOCUMENT_READER_TOKEN SSRA_DOCUMENT_GATEWAY_TOKEN
if [ "${SSRA_DOCUMENT_READING:-off}" = "on" ]; then
  if ! { [ -x "$READER_PYTHON" ] && [ -d "$READER_MODELS" ] && [ -s "$READER_LOCK" ]; }; then
    echo "The reader of documents is not in this image; reading of documents stays off" >&2
    SSRA_DOCUMENT_READING=off
  elif ! { READER_KEY_FILE="$(mint_ephemeral_key_file /tmp/ssra-document-reader.XXXXXX)" &&
    DOCUMENT_KEY_FILE="$(mint_ephemeral_key_file /tmp/ssra-document-gateway.XXXXXX)"; }; then
    echo "ERROR: failed to mint the keys for reading documents; it stays off" >&2
    SSRA_DOCUMENT_READING=off
  fi
fi
export SSRA_DOCUMENT_READING="${SSRA_DOCUMENT_READING:-off}"
start_reader() {
  # `env -i`: the reader opens files of strangers, so it gets none of the keys of this container.
  env -i PATH=/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    ORT_DISABLE_TELEMETRY=1 ${SINGLE} SSRA_RUNTIME_MODE="${SSRA_RUNTIME_MODE:-production}" \
    SSRA_DOCUMENT_READER_TOKEN_FILE="$READER_KEY_FILE" \
    SSRA_DOCUMENT_MODELS_DIR="$READER_MODELS" SSRA_DOCUMENT_MODELS_LOCK="$READER_LOCK" \
    SSRA_DOCUMENT_READER_HOST=127.0.0.1 SSRA_DOCUMENT_READER_PORT=8007 \
    SSRA_DOCUMENT_READER_THREADS="${SSRA_DOCUMENT_READER_THREADS:-$(( NPROC < 4 ? NPROC : 4 ))}" \
    nice -n 5 "$READER_PYTHON" /app/services/document-reader/server.py &
  READER_PID=$!
}
# A page with very much on it may use up the memory, so the reader is started again a few times.
READER_RESTARTS_LEFT=5
[ "$SSRA_DOCUMENT_READING" = "on" ] && start_reader

# The governed agentgateway (:8090), for the text model and for the reading of documents.
start_gateway() {
  env -u SSRA_LLM_UPSTREAM_API_KEY ${SINGLE} SSRA_DOCUMENT_READER_TOKEN_FILE="$READER_KEY_FILE" \
    SSRA_DOCUMENT_GATEWAY_TOKEN_FILE="$DOCUMENT_KEY_FILE" "$@" \
    uvicorn ssra_runtime.gateway_server:gateway_app --host 127.0.0.1 --port 8090 --no-access-log &
  GW_PID=$!
}

env ${SINGLE} SSRA_DOCUMENT_GATEWAY_TOKEN_FILE="$DOCUMENT_KEY_FILE" \
  uvicorn ssra_api.main:app --host 127.0.0.1 --port 8000 --no-access-log &
API_PID=$!

# Primary/default CPU TTS (ADR-039): Orpheus-3B Multilingual Q4_K_M GGUF (:8005) + SNAC 24 kHz ONNX
# decoder (:8004) in the isolated CPU /opt/asr-venv. Started before Sunflower so the ~2.1 GB TTS
# weights page in cleanly without 3-way disk/CPU thrashing on 2-vCPU Spaces.
TTS_LLAMA_PID=""
TTS_PID=""
ORPHEUS_EPHEMERAL_KEY_FILE=""
case "${SSRA_LOCAL_TTS_ENABLED:-0}" in
  1|true|yes|on)
    if [ -x /usr/local/bin/orpheus-llama-serve ] && [ -s "${ORPHEUS_MODEL_PATH:-/opt/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf}" ]; then
      if [ -z "${ORPHEUS_API_KEY_FILE:-}" ]; then
        if ORPHEUS_EPHEMERAL_KEY_FILE="$(mint_ephemeral_key_file /tmp/ssra-orpheus-llama.XXXXXX "${SSRA_TTS_LLAMA_API_KEY:-}")"; then
          ORPHEUS_KEY_FILE="$ORPHEUS_EPHEMERAL_KEY_FILE"
        else
          echo "ERROR: failed to mint ephemeral Orpheus llama API key file" >&2
          exit 1
        fi
      else
        ORPHEUS_KEY_FILE="${ORPHEUS_API_KEY_FILE}"
      fi
      ORPHEUS_API_KEY_FILE="${ORPHEUS_KEY_FILE}" nice -n 5 /usr/local/bin/orpheus-llama-serve &
      TTS_LLAMA_PID=$!
      env -u SSRA_TTS_LLAMA_API_KEY \
        SSRA_TTS_LLAMA_API_KEY_FILE="${ORPHEUS_KEY_FILE}" \
        SSRA_TTS_CPU_THREADS="${ASR_THREADS}" OMP_NUM_THREADS="${ASR_THREADS}" \
        OMP_WAIT_POLICY=PASSIVE GOMP_SPINCOUNT=0 ORT_DISABLE_ALL_TELEMETRY=1 PYTHONPATH="" \
        nice -n 5 /opt/asr-venv/bin/python /app/services/tts-orpheus/server.py &
      TTS_PID=$!
    else
      echo "Local Orpheus TTS assets missing; falling back to next TTS tier" >&2
      unset SSRA_LOCAL_TTS_URL ORPHEUS_TTS_URL
    fi
    ;;
  *)
    echo "Local Orpheus TTS disabled (SSRA_LOCAL_TTS_ENABLED=${SSRA_LOCAL_TTS_ENABLED:-0}); using fallback TTS" >&2
    unset SSRA_LOCAL_TTS_URL ORPHEUS_TTS_URL
    ;;
esac

# Tier-2 local CPU TTS fallback (ADR-039 Amendment): lightweight MIT SpeechT5 ONNX (:8006)
# inside the same /opt/asr-venv (zero new deps) for full-sentence synthesis on 2-vCPU Spaces.
TTS_TIER2_PID=""
case "${SSRA_LOCAL_TTS_TIER2_ENABLED:-0}" in
  1|true|yes|on)
    SPEECHT5_DIR="${SSRA_SPEECHT5_MODEL_DIR:-/opt/models/speecht5}"
    SPEECHT5_THREADS="${SSRA_SPEECHT5_CPU_THREADS:-auto}"
    case "${SPEECHT5_THREADS}" in
      ""|auto|AUTO) SPEECHT5_THREADS="${ASR_THREADS}" ;;
    esac
    if [ -s "${SPEECHT5_DIR}/decoder_model_merged_blockwise_int8.onnx" ] && [ -s "${SPEECHT5_DIR}/encoder_model_int8.onnx" ] && [ -s "${SPEECHT5_DIR}/decoder_postnet_and_vocoder.onnx" ] && [ -s "${SPEECHT5_DIR}/tokenizer.json" ] && [ -s "${SPEECHT5_DIR}/speaker_embeddings.bin" ]; then
      SSRA_SPEECHT5_MODEL_DIR="${SPEECHT5_DIR}" \
        SSRA_SPEECHT5_CPU_THREADS="${SPEECHT5_THREADS}" OMP_NUM_THREADS="${SPEECHT5_THREADS}" \
        OMP_WAIT_POLICY=PASSIVE GOMP_SPINCOUNT=0 ORT_DISABLE_ALL_TELEMETRY=1 PYTHONPATH="" \
        nice -n 5 /opt/asr-venv/bin/python /app/services/tts-speecht5/server.py &
      TTS_TIER2_PID=$!
    else
      echo "Local SpeechT5 Tier-2 TTS assets missing; skipping Tier-2 server" >&2
      unset SSRA_LOCAL_TTS_TIER2_URL
    fi
    ;;
  *)
    unset SSRA_LOCAL_TTS_TIER2_URL
    ;;
esac

# Primary speech-to-text (ADR-0033): Sunbird faster-whisper on CPU (int8; min(4, vCPUs) threads)
# on :8003. Runs a fast deterministic warm-up before reporting ready.
ASR_PID=""
case "${SSRA_ASR_ENABLED:-1}" in
  0|false|no|off)
    echo "Local faster-whisper ASR disabled (SSRA_ASR_ENABLED=${SSRA_ASR_ENABLED}); using fallback STT" >&2
    unset SSRA_LOCAL_ASR_URL
    ;;
  *)
    SSRA_ASR_CPU_THREADS="${ASR_THREADS}" OMP_NUM_THREADS="${ASR_THREADS}" \
      OMP_WAIT_POLICY=PASSIVE GOMP_SPINCOUNT=0 CT2_VERBOSE=0 \
      CT2_INTER_OP_THREADS=1 CT2_USE_EXPERIMENTAL_PACKED_GEMM=1 \
      ORT_DISABLE_ALL_TELEMETRY=1 PYTHONPATH="" \
      nice -n 5 /opt/asr-venv/bin/python /app/services/asr-whisper/server.py &
    ASR_PID=$!
    ;;
esac

LLM_PID=""
GW_PID=""
SUNFLOWER_EPHEMERAL_KEY_FILE=""
case "${SSRA_SUNFLOWER_ENABLED:-1}" in
  0|false|no|off)
    echo "Sunflower TTT model disabled (SSRA_SUNFLOWER_ENABLED=${SSRA_SUNFLOWER_ENABLED}); answers stay retrieval-only" >&2
    unset SSRA_LLM_GATEWAY_URL
    [ "$SSRA_DOCUMENT_READING" = "on" ] && start_gateway
    ;;
  *)
    if [ -z "${SUNFLOWER_API_KEY_FILE:-}" ]; then
      if SUNFLOWER_EPHEMERAL_KEY_FILE="$(mint_ephemeral_key_file /tmp/ssra-sunflower-llama.XXXXXX "${SSRA_LLM_UPSTREAM_API_KEY:-}")"; then
        SUNFLOWER_KEY_FILE="$SUNFLOWER_EPHEMERAL_KEY_FILE"
      else
        echo "ERROR: failed to mint ephemeral Sunflower llama API key file" >&2
        exit 1
      fi
    else
      SUNFLOWER_KEY_FILE="${SUNFLOWER_API_KEY_FILE}"
    fi
    # Start governed agentgateway immediately; stagger heavy 5.5 GB Sunflower GGUF load until
    # Orpheus (:8005) finishes paging in (up to 24 s) so 2-vCPU boot stays contention-free.
    start_gateway SSRA_LLM_UPSTREAM_API_KEY_FILE="${SUNFLOWER_KEY_FILE}"
    if [ -n "$TTS_LLAMA_PID" ]; then
      (
        trap 'exit 0' TERM INT
        for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
          kill -0 "$TTS_LLAMA_PID" 2>/dev/null || break
          python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8005/health', timeout=1)" >/dev/null 2>&1 && break
          sleep 2
        done
        exec env SUNFLOWER_API_KEY_FILE="${SUNFLOWER_KEY_FILE}" nice -n 5 /usr/local/bin/sunflower-serve
      ) &
      LLM_PID=$!
    else
      SUNFLOWER_API_KEY_FILE="${SUNFLOWER_KEY_FILE}" nice -n 5 /usr/local/bin/sunflower-serve &
      LLM_PID=$!
    fi
    ;;
esac

env ${SINGLE} uvicorn ssra_runtime.main:app --host 127.0.0.1 --port 8001 --no-access-log &
RT_PID=$!

env ${SINGLE} SSRA_REVOCATION_STORE_PATH="${SSRA_REVOCATION_STORE_PATH:-/tmp/ssra-web-revocations.json}" node apps/web/server.js &
WEB_PID=$!

# Less than Docker's 10 s, so a stuck service is killed here and the key files are still removed.
STOP_GRACE_SECONDS=8
stop_all() {
  # shellcheck disable=SC2086 # optional service PIDs may be empty and must then expand to nothing
  kill -TERM "$API_PID" "$RT_PID" "$WEB_PID" $GW_PID $LLM_PID $ASR_PID $TTS_PID $TTS_LLAMA_PID $TTS_TIER2_PID $READER_PID 2>/dev/null || true
  # A service that ignores TERM must not keep a broken Space alive.
  # shellcheck disable=SC2086
  (sleep "$STOP_GRACE_SECONDS"; kill -KILL "$API_PID" "$RT_PID" "$WEB_PID" $GW_PID $LLM_PID $ASR_PID $TTS_PID $TTS_LLAMA_PID $TTS_TIER2_PID $READER_PID) >/dev/null 2>&1 &
  KILLER_PID=$!
  # shellcheck disable=SC2086
  wait "$API_PID" "$RT_PID" "$WEB_PID" $GW_PID $LLM_PID $ASR_PID $TTS_PID $TTS_LLAMA_PID $TTS_TIER2_PID $READER_PID 2>/dev/null || true
  kill "$KILLER_PID" 2>/dev/null || true
  [ -n "$ORPHEUS_EPHEMERAL_KEY_FILE" ] && rm -f "$ORPHEUS_EPHEMERAL_KEY_FILE" 2>/dev/null || true
  rm -f ${READER_KEY_FILE:+"$READER_KEY_FILE"} ${DOCUMENT_KEY_FILE:+"$DOCUMENT_KEY_FILE"} 2>/dev/null || true
  [ -n "$SUNFLOWER_EPHEMERAL_KEY_FILE" ] && rm -f "$SUNFLOWER_EPHEMERAL_KEY_FILE" 2>/dev/null || true
}
trap 'stop_all; exit 0' TERM INT

while :; do
  for service in "api:$API_PID" "runtime:$RT_PID" "web:$WEB_PID"; do
    pid="${service#*:}"
    kill -0 "$pid" 2>/dev/null && continue
    wait "$pid"
    STATUS=$?
    echo "ERROR: ${service%%:*} exited (status ${STATUS}); stopping the Space" >&2
    stop_all
    [ "$STATUS" -ne 0 ] || STATUS=1
    exit "$STATUS"
  done
  if [ -n "$READER_PID" ] && ! kill -0 "$READER_PID" 2>/dev/null; then
    wait "$READER_PID"
    echo "The reader of documents exited (status $?); starts left: ${READER_RESTARTS_LEFT}" >&2
    READER_PID=""
    if [ "$READER_RESTARTS_LEFT" -gt 0 ]; then
      READER_RESTARTS_LEFT=$(( READER_RESTARTS_LEFT - 1 ))
      start_reader
    fi
  fi
  # Waiting on a background sleep lets the TERM trap run at once; it also reaps exited children, which
  # `kill -0` would otherwise still report as running.
  sleep 3 &
  wait $!
done
