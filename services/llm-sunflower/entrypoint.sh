#!/bin/sh
# Start `transformers serve` for the pinned Sunflower bnb-4bit checkpoint on CPU (ADR-0032).
#
# The image ships CPU-only torch (no CUDA, cuDNN, NCCL or Triton libraries). bitsandbytes ships
# native CPU NF4 kernels (dequantize_4bit, gemv_4bit), so the 4-bit weights run as-is. GPU hosts
# use the FP8 vLLM profile instead (docker-compose.gpu.yml --profile vllm-fp8).
set -eu

set -- transformers serve "$SUNFLOWER_MODEL" \
  --host 0.0.0.0 \
  --port "${SUNFLOWER_PORT:-8001}" \
  --device cpu \
  --dtype "${SUNFLOWER_DTYPE:-bfloat16}" \
  --attn-implementation sdpa \
  --max-model-len "${SUNFLOWER_MAX_MODEL_LEN:-32768}" \
  --reasoning "${SUNFLOWER_REASONING:-auto}"

# Use every core the container is allowed unless the operator pinned a thread count.
: "${OMP_NUM_THREADS:=$(nproc)}"
export OMP_NUM_THREADS

# `transformers serve` loads the model on its first request. Ask it to load now, in the
# background, so the first user question does not wait for the 7.9 GB load (SUNFLOWER_PRELOAD=0 skips).
case "${SUNFLOWER_PRELOAD:-1}" in
  0|false|no|off) ;;
  *)
    python - <<'PY' &
import json, os, sys, time, urllib.request

url = "http://127.0.0.1:%s/load_model" % os.environ.get("SUNFLOWER_PORT", "8001")
body = json.dumps({"model": os.environ["SUNFLOWER_MODEL"]}).encode()
for _ in range(120):
    try:
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3600) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:") and '"ready"' in line:
                    print("Sunflower model loaded and ready", file=sys.stderr)
                    sys.exit(0)
        sys.exit(0)
    except OSError:
        time.sleep(5)
print("Sunflower preload gave up; the model will load on the first request", file=sys.stderr)
PY
    ;;
esac

echo "Starting Sunflower TTT server: model=${SUNFLOWER_MODEL} device=cpu threads=${OMP_NUM_THREADS}" >&2
exec "$@"
