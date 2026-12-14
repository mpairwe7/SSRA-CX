#!/bin/sh
# Start `transformers serve` for the pinned Sunflower bnb-4bit checkpoint on CPU or GPU.
#
# SUNFLOWER_DEVICE=auto (default) uses the first CUDA GPU when one is visible and otherwise the CPU.
# bitsandbytes ships native CPU NF4 kernels (dequantize_4bit, gemv_4bit), so the same 4-bit
# weights run on either device. Continuous batching (paged attention) is enabled on GPU only.
set -eu

device="${SUNFLOWER_DEVICE:-auto}"
if [ "$device" = "auto" ]; then
  if python -c 'import sys, torch; sys.exit(0 if torch.cuda.is_available() else 1)' 2>/dev/null; then
    device="cuda:0"
  else
    device="cpu"
  fi
fi

set -- transformers serve "$SUNFLOWER_MODEL" \
  --host 0.0.0.0 \
  --port "${SUNFLOWER_PORT:-8001}" \
  --device "$device" \
  --dtype "${SUNFLOWER_DTYPE:-bfloat16}" \
  --attn-implementation sdpa \
  --max-model-len "${SUNFLOWER_MAX_MODEL_LEN:-32768}" \
  --reasoning "${SUNFLOWER_REASONING:-auto}"

case "$device" in
  cpu)
    # Use every core the container is allowed unless the operator pinned a thread count.
    : "${OMP_NUM_THREADS:=$(nproc)}"
    export OMP_NUM_THREADS
    ;;
  *)
    set -- "$@" --continuous-batching
    ;;
esac

echo "Starting Sunflower TTT server: model=${SUNFLOWER_MODEL} device=${device}" >&2
exec "$@"
