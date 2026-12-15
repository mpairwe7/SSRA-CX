# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# SSRA Assist default text-to-text (TTT) model server.
#
# Serves Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit (bitsandbytes NF4, double quant, bf16 compute)
# through `transformers serve`, an OpenAI-compatible API (/v1/chat/completions, /v1/models, /health).
# CPU-only (ADR-0032): torch is the +cpu wheel, so no CUDA, cuDNN, NCCL or Triton libraries are
# installed; bitsandbytes 0.50 ships native CPU NF4 kernels. GPU hosts use the FP8 vLLM profile.
# vLLM cannot load bitsandbytes checkpoints for the qwen3_5 architecture (see the model card),
# so this image uses Transformers; the FP8 vLLM server stays available as an opt-in profile.
#
# Targets (ADR-0031):
#   runtime   (default) - server only, ~1.5 GB. Weights come from a read-only volume that the
#                         `sunflower-model-init` Compose service fills once from the pinned revision.
#   embedded            - runtime + the pinned weights baked in (~9.5 GB) for air-gapped hosts.
#                         The weights are the lowest application layer, so their 7.9 GB layer is
#                         reused across rebuilds and deduplicated by the registry.
#
# Build:  docker buildx build -f services/llm-sunflower/Dockerfile --target embedded \
#           --secret id=hf_token,env=HF_TOKEN -t ssra-sunflower-llm:embedded .

ARG PYTHON_IMAGE=python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG SUNFLOWER_REPO=Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit
ARG SUNFLOWER_REVISION=37246b26caf4e8ed8f883fbff1e51dbf00815104

# ---------------------------------------------------------------------------
# deps: hash-locked virtualenv (CPU-only torch, transformers serve, bitsandbytes)
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS deps
# Bytecode is compiled at install time on purpose: the runtime root filesystem is read-only.
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH
COPY services/llm-sunflower/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/venv && \
    pip install --require-hashes --no-deps -r /tmp/requirements.txt
# CPU-only image: the bitsandbytes wheel ships GPU builds of its kernels (CUDA 11.8-13.2, ROCm,
# Intel XPU; about 170 MB). Keep only libbitsandbytes_cpu.so, then fail on any GPU library left.
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    find /opt/venv -path '*/site-packages/bitsandbytes/libbitsandbytes_*.so' \
      ! -name 'libbitsandbytes_cpu.so' -delete && \
    test -s "$(find /opt/venv -path '*/site-packages/bitsandbytes/libbitsandbytes_cpu.so')" && \
    sh /tmp/assert-cpu-only.sh /opt/venv && \
    python -c "import torch, bitsandbytes; assert not torch.cuda.is_available(); print('bitsandbytes', bitsandbytes.__version__, 'on torch', torch.__version__)"

# ---------------------------------------------------------------------------
# model: download the pinned revision once (BuildKit cache mount keeps it across builds)
# ---------------------------------------------------------------------------
FROM deps AS model
ARG SUNFLOWER_REPO
ARG SUNFLOWER_REVISION
ENV HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_CACHE=/models/hub
# The token is optional (the repo is public) and is passed as a BuildKit secret, never an ARG/ENV.
# huggingface-hub 2.x links Xet-backed files to a shared blob store outside the repo folder: turn
# it off, copy blobs as real files (cp -L), and fail on any broken link or missing weights.
RUN --mount=type=secret,id=hf_token,required=false \
    --mount=type=cache,target=/root/.cache/huggingface,sharing=locked \
    set -eu; \
    if [ -s /run/secrets/hf_token ]; then HF_TOKEN="$(cat /run/secrets/hf_token)"; export HF_TOKEN; fi; \
    repo_dir="models--$(echo "${SUNFLOWER_REPO}" | sed 's#/#--#g')"; \
    export HF_HUB_DISABLE_SHARED_BLOBS=1; \
    hf download "${SUNFLOWER_REPO}" --revision "${SUNFLOWER_REVISION}" \
      --cache-dir /root/.cache/huggingface/hub --exclude ".gitattributes"; \
    src="/root/.cache/huggingface/hub/${repo_dir}"; dst="/models/hub/${repo_dir}"; \
    mkdir -p "${dst}"; \
    for d in refs snapshots; do if [ -e "${src}/${d}" ]; then cp -a "${src}/${d}" "${dst}/"; fi; done; \
    cp -aL "${src}/blobs" "${dst}/"; \
    if [ -n "$(find "${dst}" -xtype l)" ]; then \
      echo "ERROR: broken links in ${dst}:" >&2; find "${dst}" -xtype l >&2; exit 1; \
    fi; \
    test -s "${dst}/snapshots/${SUNFLOWER_REVISION}/config.json"; \
    test -n "$(find -L "${dst}/snapshots/${SUNFLOWER_REVISION}" -name '*.safetensors' -size +1M)"
# `transformers serve` loads the model's processor before its weights, and Qwen3.5 ships a multimodal
# processor (tokenizer, image and video) even for text-only chat. Load it here, offline, so a missing
# dependency fails the build instead of killing the model server when it starts (issue #211).
RUN HF_HUB_OFFLINE=1 HF_HUB_CACHE=/models/hub python -c "import os; from transformers import AutoProcessor; \
p = AutoProcessor.from_pretrained(os.environ['SUNFLOWER_REPO'], revision=os.environ['SUNFLOWER_REVISION']); \
print('Sunflower processor loads:', type(p).__name__, {a: type(getattr(p, a, None)).__name__ for a in ('tokenizer', 'image_processor', 'video_processor')})"

# ---------------------------------------------------------------------------
# base: shared, non-root runtime layout
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS base
ARG SUNFLOWER_REPO
ARG SUNFLOWER_REVISION
LABEL org.opencontainers.image.title="ssra-sunflower-llm" \
      org.opencontainers.image.description="Sunflower-Qwen3.5-9B bnb-4bit default text model for SSRA Assist (transformers serve, OpenAI-compatible)" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX" \
      org.opencontainers.image.licenses="NOASSERTION" \
      ai.ssra.model.repo="${SUNFLOWER_REPO}" \
      ai.ssra.model.revision="${SUNFLOWER_REVISION}"
RUN groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home --no-log-init ssra && \
    install -d -o 10001 -g 10001 -m 0750 /models /models/hub
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    HF_HUB_CACHE=/models/hub \
    HF_HOME=/tmp/hf_home \
    XDG_CACHE_HOME=/tmp/.cache \
    HF_XET_CHUNK_CACHE_SIZE_BYTES=0 \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TRANSFORMERS_OFFLINE=1 \
    DO_NOT_TRACK=1 \
    SUNFLOWER_MODEL="${SUNFLOWER_REPO}@${SUNFLOWER_REVISION}" \
    SUNFLOWER_PORT=8001 \
    SUNFLOWER_MAX_MODEL_LEN=32768 \
    SUNFLOWER_REASONING=auto \
    SUNFLOWER_PRELOAD=1 \
    SUNFLOWER_DTYPE=bfloat16
WORKDIR /srv
EXPOSE 8001
STOPSIGNAL SIGTERM
# /health answers 503 if the model process dies; allow up to 5 minutes for the 7.9 GB load.
HEALTHCHECK --interval=15s --timeout=5s --start-period=300s --retries=5 \
  CMD ["python", "-c", "import os,sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('SUNFLOWER_PORT','8001'), timeout=4).status == 200 else 1)"]
# Pre-quantized checkpoint: no --quantization flag (the bnb config ships in config.json).
# The entrypoint serves on CPU and preloads the weights in the background.
COPY --chmod=0555 services/llm-sunflower/entrypoint.sh /usr/local/bin/sunflower-serve
CMD ["/usr/local/bin/sunflower-serve"]

# ---------------------------------------------------------------------------
# embedded: weights baked in (lower layer) - for air-gapped / sovereign hosts
# ---------------------------------------------------------------------------
FROM base AS embedded
# Baked weights live outside /models so a Compose volume mounted there cannot shadow them.
COPY --link --from=model --chown=10001:10001 /models/hub /opt/models/hub
COPY --link --from=deps /opt/venv /opt/venv
ENV HF_HUB_CACHE=/opt/models/hub
USER 10001:10001

# ---------------------------------------------------------------------------
# runtime (default, last stage): weights mounted read-only at /models/hub
# ---------------------------------------------------------------------------
FROM base AS runtime
COPY --link --from=deps /opt/venv /opt/venv
USER 10001:10001
