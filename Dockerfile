# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Hardened Multi-Stage Container for SSRA Assist Unified Space Runtime (CIS Docker Benchmark v1.7)
# CPU image for the Hugging Face Space. The explicit `space-rd` target embeds the SHA-256-verified
# primary GGUF and runs it with llama.cpp b12464 in reference mode. The separate
# `space-rd-weightless` target provides a Sunflower-free reference rollback while retaining the
# separate CPU ASR model. The default target carries only the app and ASR runtime; it omits llama.cpp
# and the GGUF. OQ-018 remains the production gate.
# No Torch, CUDA, Transformers, bitsandbytes, torchvision, or Triton packages are installed in TTT.
ARG LLAMA_CPP_IMAGE=ghcr.io/ggml-org/llama.cpp:server-b12464@sha256:5b43086e3ba7ea5794d72904654f6cd41224a9b1c6ac0398f4940ee380d30f23
ARG PYTHON_IMAGE=python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG SUNFLOWER_REPO=landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m
ARG SUNFLOWER_REVISION=d35ef9911900abbdd8890598148cc4bc8638ddc8
ARG SUNFLOWER_SHA256=ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc
# Primary speech-to-text (ADR-0033): Sunbird faster-whisper (CTranslate2), CPU int8, 4 threads.
# The repo is gated: the HF_TOKEN build secret must belong to an account that accepted its terms.
ARG ASR_REPO=Sunbird/faster-whisper-51-african-languages
ARG ASR_REVISION=fcb165d5fa98b771e745ffcb0b8c886771038da9
# Primary/default TTS (ADR-0039): Apache-2.0 Q4_K_M GGUF conversion of Sunbird/orpheus-3b-tts-multilingual
# paired with MIT SNAC 24 kHz ONNX CPU decoder; embedded only in `space-rd` while OQ-018 is open.
ARG ORPHEUS_REPO=mradermacher/orpheus-3b-tts-multilingual-GGUF
ARG ORPHEUS_REVISION=c3f6b05d876c51cc9e2321d705e9a856b26304cc
ARG ORPHEUS_SHA256=e72b7bbabfab1fe19772b54e805aab902d92e080d7dc3a4a46c7161eb95d7037
ARG SNAC_ONNX_REPO=onnx-community/snac_24khz-ONNX
ARG SNAC_ONNX_REVISION=f317cdff7efb7b2a63148c9e68bbb0320fe629a1
ARG SNAC_ONNX_SHA256=9e2991fce96c3b49c508304e656052f4f6b860fe8432164fcd976eee195fd4f0
# Local Tier-2 CPU TTS fallback (ADR-039 Amendment): MIT SpeechT5 ONNX (pure 81-char vocab,
# zero GPL espeak-ng, zero new deps) pinned inline and embedded exclusively in `space-rd` while OQ-018 is open.

FROM node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143 AS node_runtime
RUN mkdir -p /opt/node-libs && cp -a /usr/lib/*/libstdc++.so.6* /opt/node-libs/

# Extract the server and CPU backend libraries from the official, attested b12464 release archive.
# The checksum is listed in ggml-org/llama.cpp's SLSA provenance; only llama-server and required
# CPU .so files are retained. The pinned CPU server image supplies libgomp and remains a build stage.
FROM ${PYTHON_IMAGE} AS llama_unpack
ADD --checksum=sha256:7dd1899af7f0ddda42920d383b7dcda7097c1e5e45fcef582b68ea66badb46de \
    https://github.com/ggml-org/llama.cpp/releases/download/b12464/llama-b12464-bin-ubuntu-x64.tar.gz \
    /tmp/llama-b12464-bin-ubuntu-x64.tar.gz
COPY services/llm-sunflower/extract-runtime.sh /tmp/extract-runtime.sh
RUN /bin/sh /tmp/extract-runtime.sh /tmp/llama-b12464-bin-ubuntu-x64.tar.gz /opt/llama-cpp

FROM ${LLAMA_CPP_IMAGE} AS llama_cpu_runtime

# Space R&D model payload: the explicit R&D target embeds the public GGUF at build time by immutable
# Hub commit, and BuildKit verifies its digest. The default production image remains weightless while
# OQ-018 is open.
FROM scratch AS llm_model
ADD --checksum=sha256:ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc \
    https://huggingface.co/landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m/resolve/d35ef9911900abbdd8890598148cc4bc8638ddc8/Sunflower-Qwen3.5-9B-Q4_K_M.gguf \
    /Sunflower-Qwen3.5-9B-Q4_K_M.gguf

FROM scratch AS tts_model
ADD --checksum=sha256:e72b7bbabfab1fe19772b54e805aab902d92e080d7dc3a4a46c7161eb95d7037 \
    https://huggingface.co/mradermacher/orpheus-3b-tts-multilingual-GGUF/resolve/c3f6b05d876c51cc9e2321d705e9a856b26304cc/orpheus-3b-tts-multilingual.Q4_K_M.gguf \
    /orpheus-3b-tts-multilingual.Q4_K_M.gguf

FROM scratch AS snac_model
ADD --checksum=sha256:9e2991fce96c3b49c508304e656052f4f6b860fe8432164fcd976eee195fd4f0 \
    https://huggingface.co/onnx-community/snac_24khz-ONNX/resolve/f317cdff7efb7b2a63148c9e68bbb0320fe629a1/onnx/decoder_model.onnx \
    /snac_24khz_decoder.onnx

# The decoder of the second voice in 8 bits, made from the pinned uncompressed one (ADR-056). The hash
# of the result is checked too: the same versions write the same file on every x86-64 computer.
FROM ${PYTHON_IMAGE} AS speecht5_decoder
COPY services/tts-speecht5/quantize-requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    pip install --disable-pip-version-check --require-hashes --no-deps -r /tmp/requirements.txt
ADD --checksum=sha256:c055656c559c5d17055a87d5c7ec544326b8852d372f171ce27c52945d836465 \
    https://huggingface.co/Xenova/speecht5_tts/resolve/1723781b8ce2d02f0400c8337be04ae8ee3d6d56/onnx/decoder_model_merged.onnx \
    /tmp/decoder_model_merged.onnx
COPY services/tts-speecht5/quantize_decoder.py /tmp/quantize_decoder.py
RUN mkdir /out && \
    ORT_DISABLE_TELEMETRY=1 python -I /tmp/quantize_decoder.py /tmp/decoder_model_merged.onnx /out/decoder_model_merged_blockwise_int8.onnx && \
    echo "6f4967294a9926e68bf5c70efc75186793f48f74ee16df277b6bca31b2bd99a0  /out/decoder_model_merged_blockwise_int8.onnx" | sha256sum -c -

FROM scratch AS speecht5_model
ADD --checksum=sha256:ebeeed288a988c958c48b454c97305c38e0d10cbd4caaa54954759a988ec6967 \
    https://huggingface.co/Xenova/speecht5_tts/resolve/1723781b8ce2d02f0400c8337be04ae8ee3d6d56/onnx/encoder_model_int8.onnx \
    /encoder_model_int8.onnx
COPY --from=speecht5_decoder \
    /out/decoder_model_merged_blockwise_int8.onnx \
    /decoder_model_merged_blockwise_int8.onnx
ADD --checksum=sha256:26408d9b8b3e83e66a3ef614a5621b84cacdcabd81b3a6a2fa984eb788566e6c \
    https://huggingface.co/Xenova/speecht5_tts/resolve/1723781b8ce2d02f0400c8337be04ae8ee3d6d56/onnx/decoder_postnet_and_vocoder.onnx \
    /decoder_postnet_and_vocoder.onnx
ADD --checksum=sha256:1381e2dfcd93595198d95641e3d39a949a2e4182b9861e4af4f48a7169eff630 \
    https://huggingface.co/Xenova/speecht5_tts/resolve/1723781b8ce2d02f0400c8337be04ae8ee3d6d56/tokenizer.json \
    /tokenizer.json
ADD --checksum=sha256:7384027325428d6eda21f47213572541443f5864044295a2e5c07fbaaf372bb3 \
    https://huggingface.co/datasets/Xenova/transformers.js-docs/resolve/542437c29cc5273cfd29e25c77696f2b349badd7/speaker_embeddings.bin \
    /speaker_embeddings.bin

# The reader of documents with its models, for the evaluation in the R&D demo only (ADR-059). The files
# and digests are those of libs/ssra_documents/src/ssra_documents/models.lock.json, and a test compares
# them. The reader has packages of its own, as in services/document-reader/Dockerfile.
FROM scratch AS document_models
ADD --checksum=sha256:d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e \
    https://huggingface.co/PaddlePaddle/PP-OCRv6_small_det_onnx/resolve/28fe5895c24fd108c19eb3e8479f4ab385fbfc62/inference.onnx \
    /PP-OCRv6_small_det_onnx/inference.onnx
ADD --checksum=sha256:193f435274bf9f0b5f71a929bbfbcf148282df7e633b34e7c373e8f44741b516 \
    https://huggingface.co/PaddlePaddle/PP-OCRv6_small_det_onnx/resolve/28fe5895c24fd108c19eb3e8479f4ab385fbfc62/inference.yml \
    /PP-OCRv6_small_det_onnx/inference.yml
ADD --checksum=sha256:af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92 \
    https://huggingface.co/PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx/resolve/7330ab7039123e46af2dc03154b9969aa412c61d/inference.onnx \
    /PP-LCNet_x1_0_doc_ori_onnx/inference.onnx
ADD --checksum=sha256:9e195eb729a8173588cd0e8a852c8b373aa606e79e77b4ac7d8346f5426caf26 \
    https://huggingface.co/PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx/resolve/7330ab7039123e46af2dc03154b9969aa412c61d/inference.yml \
    /PP-LCNet_x1_0_doc_ori_onnx/inference.yml
ADD --checksum=sha256:5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634 \
    https://huggingface.co/PaddlePaddle/PP-OCRv6_small_rec_onnx/resolve/b8f84f0b80c529de40b4fbb3544b84fa7233a513/inference.onnx \
    /PP-OCRv6_small_rec_onnx/inference.onnx
ADD --checksum=sha256:ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1 \
    https://huggingface.co/PaddlePaddle/PP-OCRv6_small_rec_onnx/resolve/b8f84f0b80c529de40b4fbb3544b84fa7233a513/inference.yml \
    /PP-OCRv6_small_rec_onnx/inference.yml
ADD --checksum=sha256:799113ebf267fbe742deb99eb36e8d42c9ddc5291ceacf92add41b4d52a59110 \
    https://huggingface.co/PaddlePaddle/arabic_PP-OCRv5_mobile_rec_onnx/resolve/14aaedcd75825982689ecf5cd64ab33ee083215a/inference.onnx \
    /arabic_PP-OCRv5_mobile_rec_onnx/inference.onnx
ADD --checksum=sha256:21368419e6c016c31db55d316d59e11c128e1913e6e6fe10287084710043d3a6 \
    https://huggingface.co/PaddlePaddle/arabic_PP-OCRv5_mobile_rec_onnx/resolve/14aaedcd75825982689ecf5cd64ab33ee083215a/inference.yml \
    /arabic_PP-OCRv5_mobile_rec_onnx/inference.yml
ADD --checksum=sha256:b5f833dfc5d0eb71da397b4efa06ebeee9b431b690a47d6af40d77d8eabc557f \
    https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec_onnx/resolve/3fafbc3b5dcf93dd72add9f48368be8a3a2cd33b/inference.onnx \
    /en_PP-OCRv5_mobile_rec_onnx/inference.onnx
ADD --checksum=sha256:27e91d0582f40168aa218303c76e184bc78fa7a5d105aad0cfbad8458b441067 \
    https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec_onnx/resolve/3fafbc3b5dcf93dd72add9f48368be8a3a2cd33b/inference.yml \
    /en_PP-OCRv5_mobile_rec_onnx/inference.yml

FROM ${PYTHON_IMAGE} AS document_reader_packages
COPY services/document-reader/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/reader-venv && \
    /opt/reader-venv/bin/pip install --disable-pip-version-check --require-hashes --no-deps --only-binary :all: \
      -r /tmp/requirements.txt && \
    /opt/reader-venv/bin/pip uninstall --yes pip
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt/reader-venv

# Hash-locked CPU ASR virtualenv (faster-whisper + CTranslate2; no torch/CUDA), isolated like the LLM.
FROM ${PYTHON_IMAGE} AS asr_deps
COPY services/asr-whisper/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/asr-venv && \
    /opt/asr-venv/bin/pip install --disable-pip-version-check --require-hashes --no-deps -r /tmp/requirements.txt
# CTranslate2 bundles no CUDA libraries (it would dlopen libcublas only on a GPU host); keep it that way.
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt/asr-venv

# Pinned ASR weights (gated repo). Without a token (pull-request builds) the image is built without
# them and the runtime falls back to the next ASR tier; with a token the download must succeed.
# ASR_REQUIRE_WEIGHTS=1 (set by docker-publish on pushes) makes a missing token fail the build, and
# because the RUN step references it, a weightless cache layer from a 0-build is never reused.
FROM asr_deps AS asr_model
ARG ASR_REPO
ARG ASR_REVISION
ARG ASR_REQUIRE_WEIGHTS=0
RUN --mount=type=secret,id=HF_TOKEN,required=false \
    --mount=type=cache,target=/root/.cache/huggingface,sharing=locked \
    set -eu; \
    mkdir -p /opt/models/hub; \
    if [ ! -s /run/secrets/HF_TOKEN ]; then \
      if [ "${ASR_REQUIRE_WEIGHTS}" = "1" ]; then \
        echo "ERROR: ASR_REQUIRE_WEIGHTS=1 but no HF_TOKEN build secret for gated ${ASR_REPO}" >&2; \
        exit 1; \
      fi; \
      echo "WARNING: no HF_TOKEN build secret; ${ASR_REPO} is gated and is NOT embedded" >&2; \
      exit 0; \
    fi; \
    HF_TOKEN="$(cat /run/secrets/HF_TOKEN)"; export HF_TOKEN; \
    export HF_HUB_DISABLE_SHARED_BLOBS=1; \
    repo_dir="models--$(echo "${ASR_REPO}" | sed 's#/#--#g')"; \
    /opt/asr-venv/bin/hf download "${ASR_REPO}" --revision "${ASR_REVISION}" \
      --cache-dir /root/.cache/huggingface/hub; \
    src="/root/.cache/huggingface/hub/${repo_dir}"; dst="/opt/models/hub/${repo_dir}"; \
    mkdir -p "${dst}"; \
    for d in refs snapshots; do if [ -e "${src}/${d}" ]; then cp -a "${src}/${d}" "${dst}/"; fi; done; \
    cp -aL "${src}/blobs" "${dst}/"; \
    if [ -n "$(find "${dst}" -xtype l)" ]; then \
      echo "ERROR: broken links in ${dst}:" >&2; find "${dst}" -xtype l >&2; exit 1; \
    fi; \
    test -s "${dst}/snapshots/${ASR_REVISION}/model.bin"

FROM ${PYTHON_IMAGE} AS runtime
ARG ASR_REPO
ARG ASR_REVISION

LABEL org.opencontainers.image.title="ssra-cx-space" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX"

COPY --from=node_runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node_runtime /opt/node-libs/ /usr/local/lib/
RUN install -d /opt/models
COPY --link --from=asr_model --chown=10001:10001 /opt/models/hub /opt/models/hub
COPY --link --from=asr_deps /opt/asr-venv /opt/asr-venv
COPY --chmod=0555 services/llm-sunflower/entrypoint.sh /usr/local/bin/sunflower-serve
COPY --chmod=0555 infra/space/start.sh /usr/local/bin/ssra-space-start

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    LOG_FORMAT=json \
    HF_HUB_OFFLINE=1 \
    SSRA_RUNTIME_MODE=production \
    NODE_ENV=production \
    HOSTNAME="0.0.0.0" \
    PORT=7860 \
    INTERNAL_API_URL="http://127.0.0.1:8000" \
    INTERNAL_RUNTIME_URL="http://127.0.0.1:8001" \
    SSRA_SUNFLOWER_ENABLED=0 \
    SSRA_LOCAL_TTS_ENABLED=0 \
    SSRA_LOCAL_TTS_TIER2_ENABLED=0 \
    SSRA_LLM_COMPOSE_MODE=off \
    SSRA_ASR_ENABLED=1 \
    SSRA_ASR_MODEL="${ASR_REPO}" \
    SSRA_ASR_REVISION="${ASR_REVISION}" \
    SSRA_ASR_DEVICE=cpu \
    SSRA_ASR_COMPUTE_TYPE=int8 \
    SSRA_ASR_CPU_THREADS=auto \
    SSRA_ASR_BEAM_SIZE=auto \
    SSRA_ASR_MAX_NEW_TOKENS=224 \
    SSRA_ASR_PORT=8003 \
    SSRA_LOCAL_ASR_URL="http://127.0.0.1:8003" \
    SSRA_LOCAL_ASR_TIMEOUT_SECONDS=18 \
    OMP_WAIT_POLICY=PASSIVE \
    GOMP_SPINCOUNT=0 \
    HF_HUB_CACHE=/opt/models/hub \
    HF_HOME=/tmp/hf_home \
    HF_HUB_DISABLE_TELEMETRY=1 \
    ORT_DISABLE_TELEMETRY=1 \
    MALLOC_ARENA_MAX=2 \
    PYTHONPATH="/app/libs/ssra_core/src:/app/libs/ssra_documents/src:/app/libs/ssra_security/src:/app/libs/ssra_rules/src:/app/libs/ssra_llm/src:/app/libs/ssra_mcp/src:/app/libs/ssra_adapters/src:/app/libs/ssra_testing/src:/app/mcp-servers/knowledge/src:/app/mcp-servers/tax-facts/src:/app/mcp-servers/official-channels/src:/app/mcp-servers/taxpayer/src:/app/mcp-servers/ledger/src:/app/mcp-servers/payments-info/src:/app/mcp-servers/tcc/src:/app/mcp-servers/customs/src:/app/mcp-servers/cases/src:/app/mcp-servers/appointments/src:/app/mcp-servers/notifications/src:/app/services/api/src:/app/services/agent-runtime/src:/app/services/channel-gateway/src:/app/services/voice/src:/app/services/workers/src"

RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    node --version && \
    groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home ssra && \
    pip install --disable-pip-version-check "fastapi==0.168.0" "uvicorn==0.56.0" "pydantic==2.14.4" "pydantic-settings==2.16.4" "pyyaml==6.0.4" "langgraph==1.3.3" "httpx==0.29.0" "jsonschema==4.26.0" "sqlalchemy==2.1.10" "structlog==26.1.0" "stamina==26.2.0" "tenacity==9.2.1" "cryptography==50.0.2"

# The whole image is CPU-only: no CUDA/ROCm/XPU/Triton library in any virtualenv or system path.
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt /usr/local /usr/lib

WORKDIR /app
COPY --chown=10001:10001 package.json pnpm-lock.yaml pnpm-workspace.yaml pyproject.toml uv.lock ./
COPY --chown=10001:10001 ai ./ai
COPY --chown=10001:10001 infra/gateway/mcp-tool-hashes.lock.json ./infra/gateway/mcp-tool-hashes.lock.json
COPY --chown=10001:10001 knowledge ./knowledge
COPY --chown=10001:10001 libs ./libs
COPY --chown=10001:10001 mcp-servers ./mcp-servers
COPY --chown=10001:10001 services ./services
COPY --chown=10001:10001 packages ./packages
COPY --chown=10001:10001 apps/web ./apps/web
COPY --chown=10001:10001 apps/console ./apps/console
COPY --chown=10001:10001 evals/reports/latest-eval-report.json ./evals/reports/latest-eval-report.json
COPY --chown=10001:10001 evals/rubrics/launch-gates.yaml ./evals/rubrics/launch-gates.yaml

USER 10001:10001
EXPOSE 7860
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7860/healthz')"]
CMD ["/usr/local/bin/ssra-space-start"]

# Explicit R&D-only image: the user-facing Space README and page title identify this as a demo.
# Reference mode keeps process-local stores and synthetic fixtures out of production deployment.
FROM runtime AS space-with-sunflower
ARG SUNFLOWER_REPO
ARG SUNFLOWER_REVISION
ARG SUNFLOWER_SHA256
ARG ORPHEUS_REPO
ARG ORPHEUS_REVISION
ARG ORPHEUS_SHA256
ARG SNAC_ONNX_REPO
ARG SNAC_ONNX_REVISION
ARG SNAC_ONNX_SHA256
ARG LLAMA_CPP_IMAGE
LABEL org.opencontainers.image.licenses="NOASSERTION" \
      ai.ssra.deployment.stage="r-and-d" \
      ai.ssra.model.repo="${SUNFLOWER_REPO}" \
      ai.ssra.model.revision="${SUNFLOWER_REVISION}" \
      ai.ssra.model.sha256="${SUNFLOWER_SHA256}" \
      ai.ssra.model.license="Apache-2.0" \
      ai.ssra.tts.model.repo="${ORPHEUS_REPO}" \
      ai.ssra.tts.model.revision="${ORPHEUS_REVISION}" \
      ai.ssra.tts.model.sha256="${ORPHEUS_SHA256}" \
      ai.ssra.tts.model.license="Apache-2.0" \
      ai.ssra.tts.vocoder.repo="${SNAC_ONNX_REPO}" \
      ai.ssra.tts.vocoder.revision="${SNAC_ONNX_REVISION}" \
      ai.ssra.tts.vocoder.sha256="${SNAC_ONNX_SHA256}" \
      ai.ssra.tts.vocoder.license="MIT" \
      ai.ssra.llama.cpp.image="${LLAMA_CPP_IMAGE}"
ENV SUNFLOWER_REPO="${SUNFLOWER_REPO}" \
    SUNFLOWER_REVISION="${SUNFLOWER_REVISION}" \
    SUNFLOWER_SHA256="${SUNFLOWER_SHA256}" \
    SUNFLOWER_MODEL="ssra-sovereign/sunflower-qwen3.5-9b" \
    SUNFLOWER_MODEL_PATH="/opt/models/Sunflower-Qwen3.5-9B-Q4_K_M.gguf" \
    SUNFLOWER_SERVER_BIN="/opt/llama-cpp/llama-server" \
    SUNFLOWER_HOST=127.0.0.1 \
    SUNFLOWER_THREADS=auto \
    SUNFLOWER_HTTP_THREADS=1 \
    SUNFLOWER_POLL=0 \
    SUNFLOWER_PORT=8002 \
    SUNFLOWER_MAX_MODEL_LEN=2048 \
    SUNFLOWER_BATCH_SIZE=256 \
    SUNFLOWER_UBATCH_SIZE=128 \
    SUNFLOWER_CACHE_RAM_MIB=256 \
    SUNFLOWER_REASONING=off \
    ORPHEUS_REPO="${ORPHEUS_REPO}" \
    ORPHEUS_REVISION="${ORPHEUS_REVISION}" \
    ORPHEUS_SHA256="${ORPHEUS_SHA256}" \
    ORPHEUS_MODEL="ssra-sovereign/orpheus-3b-tts-multilingual" \
    ORPHEUS_MODEL_PATH="/opt/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf" \
    ORPHEUS_SERVER_BIN="/opt/llama-cpp/llama-server" \
    ORPHEUS_LLAMA_HOST=127.0.0.1 \
    ORPHEUS_LLAMA_PORT=8005 \
    ORPHEUS_THREADS=auto \
    ORPHEUS_MAX_MODEL_LEN=1536 \
    ORPHEUS_CACHE_RAM_MIB=128 \
    ORPHEUS_SLOT_PROMPT_SIMILARITY=0.1 \
    SSRA_TTS_HOST=127.0.0.1 \
    SSRA_TTS_PORT=8004 \
    SSRA_TTS_LLAMA_HOST=127.0.0.1 \
    SSRA_TTS_LLAMA_PORT=8005 \
    SSRA_TTS_SNAC_ONNX_PATH="/opt/models/snac_24khz_decoder.onnx" \
    SSRA_TTS_CPU_THREADS=auto \
    SSRA_TTS_MAX_TOKENS=auto \
    SSRA_TTS_CHUNK_MAX_CHARS=auto \
    SSRA_ORPHEUS_2VCPU_MAX_CHARS=auto \
    SSRA_TTS_MIN_RMS=0.015 \
    SSRA_TTS_LLAMA_TIMEOUT_SECONDS=32 \
    SSRA_LOCAL_TTS_TIMEOUT_SECONDS=34 \
    LLM_MODEL="ssra-sovereign/sunflower-qwen3.5-9b" \
    SSRA_VLLM_SUNFLOWER_URL="http://127.0.0.1:8002/v1" \
    SSRA_LLM_GATEWAY_URL="http://127.0.0.1:8090/v1" \
    SSRA_LLM_UPSTREAM_URL="http://127.0.0.1:8002/v1" \
    SSRA_LLM_MODEL="ssra-sovereign/sunflower-qwen3.5-9b" \
    SSRA_LLM_TIMEOUT_SECONDS=9 \
    SSRA_LLM_UPSTREAM_TIMEOUT_SECONDS=10 \
    SSRA_LLM_TIMEOUT_COOLDOWN_SECONDS=20 \
    SSRA_LLM_MAX_TOKENS=160 \
    SSRA_LLM_MAX_TOKENS_CAP=512 \
    SSRA_SUNFLOWER_ENABLED=0 \
    SSRA_LOCAL_TTS_ENABLED=0 \
    SSRA_LOCAL_TTS_TIER2_ENABLED=0
USER 0:0
RUN install -d /opt/llama-cpp /opt/models /usr/share/licenses/sunflower /usr/share/licenses/orpheus-tts /usr/share/licenses/snac-24khz
COPY --chown=10001:10001 LICENSE /usr/share/licenses/sunflower/LICENSE
COPY --chown=10001:10001 LICENSE /usr/share/licenses/orpheus-tts/LICENSE
COPY --chown=10001:10001 services/tts-orpheus/LICENSE.snac-mit /usr/share/licenses/snac-24khz/LICENSE
COPY --chmod=0555 services/tts-orpheus/entrypoint.sh /usr/local/bin/orpheus-llama-serve
COPY --chown=10001:10001 --from=llama_unpack /opt/llama-cpp/ /opt/llama-cpp/
COPY --chown=10001:10001 --from=llama_cpu_runtime /usr/lib/*/libgomp.so.1* /opt/llama-cpp/
ENV SUNFLOWER_LD_LIBRARY_PATH="/opt/llama-cpp:/usr/local/lib" \
    ORPHEUS_LD_LIBRARY_PATH="/opt/llama-cpp:/usr/local/lib"
RUN LD_LIBRARY_PATH=/opt/llama-cpp:/usr/local/lib ldd /opt/llama-cpp/llama-server > /tmp/llama-ldd.txt && \
    ! grep -q 'not found' /tmp/llama-ldd.txt
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt/llama-cpp /usr/local /usr/lib
COPY --link --from=llm_model --chown=10001:10001 /Sunflower-Qwen3.5-9B-Q4_K_M.gguf /opt/models/Sunflower-Qwen3.5-9B-Q4_K_M.gguf
COPY --link --from=tts_model --chown=10001:10001 /orpheus-3b-tts-multilingual.Q4_K_M.gguf /opt/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf
COPY --link --from=snac_model --chown=10001:10001 /snac_24khz_decoder.onnx /opt/models/snac_24khz_decoder.onnx
USER 10001:10001

# Stable target name used by the R&D-only publisher and Space deploy workflow.
# SpeechT5 ONNX Tier-2 fallback assets and non-overridable pins live exclusively in `space-rd`.
# The text model is loaded and served, but it does not word the answers (ADR-047).
# Reading of documents is on here, for evaluation, and in no other target (ADR-059).
FROM space-with-sunflower AS space-rd
LABEL ai.ssra.tts.tier2.model.repo="Xenova/speecht5_tts" \
      ai.ssra.tts.tier2.model.revision="1723781b8ce2d02f0400c8337be04ae8ee3d6d56" \
      ai.ssra.tts.tier2.model.sha256="c055656c559c5d17055a87d5c7ec544326b8852d372f171ce27c52945d836465" \
      ai.ssra.tts.tier2.decoder.sha256="6f4967294a9926e68bf5c70efc75186793f48f74ee16df277b6bca31b2bd99a0" \
      ai.ssra.tts.tier2.model.license="MIT" \
      ai.ssra.documents.models.publisher="PaddlePaddle" \
      ai.ssra.documents.models.license="Apache-2.0"
ENV SSRA_RUNTIME_MODE=reference \
    SSRA_DEPLOYMENT_STAGE=r-and-d \
    SSRA_SUNFLOWER_ENABLED=1 \
    SSRA_LLM_COMPOSE_MODE=off \
    SSRA_TRUSTED_PROXY_HOPS=1 \
    SSRA_LOCAL_TTS_ENABLED=1 \
    SSRA_LOCAL_TTS_URL="http://127.0.0.1:8004" \
    SPEECHT5_REPO="Xenova/speecht5_tts" \
    SPEECHT5_REVISION="1723781b8ce2d02f0400c8337be04ae8ee3d6d56" \
    SSRA_SPEECHT5_MODEL_DIR="/opt/models/speecht5" \
    SSRA_SPEECHT5_HOST=127.0.0.1 \
    SSRA_SPEECHT5_PORT=8006 \
    SSRA_SPEECHT5_CPU_THREADS=auto \
    SSRA_SPEECHT5_TIMEOUT_SECONDS=34 \
    SSRA_LOCAL_TTS_TIER2_TIMEOUT_SECONDS=34 \
    SSRA_LOCAL_TTS_TIER2_ENABLED=1 \
    SSRA_LOCAL_TTS_TIER2_URL="http://127.0.0.1:8006" \
    SSRA_DOCUMENT_READING=on \
    SSRA_DOCUMENT_MAX_PAGES=2 \
    SSRA_DOCUMENT_GATEWAY_URL="http://127.0.0.1:8090" \
    SSRA_DOCUMENT_READER_URL="http://127.0.0.1:8007"
USER 0:0
RUN install -d /opt/models/speecht5 /opt/models/documents /usr/share/licenses/speecht5-tts \
      /usr/share/licenses/document-models
COPY --chown=10001:10001 LICENSE /usr/share/licenses/document-models/LICENSE
COPY --from=document_reader_packages /opt/reader-venv /opt/reader-venv
COPY --link --from=document_models --chown=10001:10001 / /opt/models/documents/
COPY --chown=10001:10001 services/tts-speecht5/LICENSE.speecht5-mit /usr/share/licenses/speecht5-tts/LICENSE
COPY --link --from=speecht5_model --chown=10001:10001 / /opt/models/speecht5/
USER 10001:10001

# Sunflower/Orpheus-free rollback for the public R&D Space. Keep reference mode and the disclosure
# active; the production `runtime` target remains fail-closed and is never used as a demo rollback.
FROM runtime AS space-rd-weightless
LABEL ai.ssra.deployment.stage="r-and-d" \
      ai.ssra.sunflower.enabled="false" \
      ai.ssra.tts.enabled="false" \
      ai.ssra.tts.tier2.enabled="false"
ENV SSRA_RUNTIME_MODE=reference \
    SSRA_DEPLOYMENT_STAGE=r-and-d \
    SSRA_SUNFLOWER_ENABLED=0 \
    SSRA_LOCAL_TTS_ENABLED=0 \
    SSRA_LOCAL_TTS_TIER2_ENABLED=0 \
    SSRA_TRUSTED_PROXY_HOPS=1 \
    SSRA_LLM_COMPOSE_MODE=off

# Keep the default target last so production builds stay weightless while OQ-018 is open.
FROM runtime AS default
