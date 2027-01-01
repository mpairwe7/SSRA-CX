# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# CPU-only Orpheus-3B Multilingual Q4_K_M GGUF + SNAC 24 kHz ONNX TTS Server (ADR-039).
# Uses pinned llama.cpp b12464 and hash-locked CPU-only onnxruntime + numpy (zero Torch/CUDA).
#
# Targets:
#   runtime   (default) - native CPU server; operator supplies verified read-only model files.
#   embedded            - same runtime with SHA-256-pinned GGUF + SNAC ONNX baked into /opt/models.

ARG PYTHON_IMAGE=python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG LLAMA_CPP_IMAGE=ghcr.io/ggml-org/llama.cpp:server-b12464@sha256:5b43086e3ba7ea5794d72904654f6cd41224a9b1c6ac0398f4940ee380d30f23
ARG ORPHEUS_REPO=mradermacher/orpheus-3b-tts-multilingual-GGUF
ARG ORPHEUS_REVISION=c3f6b05d876c51cc9e2321d705e9a856b26304cc
ARG ORPHEUS_SHA256=e72b7bbabfab1fe19772b54e805aab902d92e080d7dc3a4a46c7161eb95d7037
ARG SNAC_ONNX_REPO=onnx-community/snac_24khz-ONNX
ARG SNAC_ONNX_REVISION=f317cdff7efb7b2a63148c9e68bbb0320fe629a1
ARG SNAC_ONNX_SHA256=9e2991fce96c3b49c508304e656052f4f6b860fe8432164fcd976eee195fd4f0

FROM ${PYTHON_IMAGE} AS llama_unpack
ADD --checksum=sha256:7dd1899af7f0ddda42920d383b7dcda7097c1e5e45fcef582b68ea66badb46de \
    https://github.com/ggml-org/llama.cpp/releases/download/b12464/llama-b12464-bin-ubuntu-x64.tar.gz \
    /tmp/llama-b12464-bin-ubuntu-x64.tar.gz
COPY services/llm-sunflower/extract-runtime.sh /tmp/extract-runtime.sh
RUN /bin/sh /tmp/extract-runtime.sh /tmp/llama-b12464-bin-ubuntu-x64.tar.gz /opt/llama-cpp

FROM ${LLAMA_CPP_IMAGE} AS llama_cpu_runtime

FROM node:24.24.0-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS native_libs
RUN mkdir -p /opt/native-libs && \
    cp -a /usr/lib/*/libstdc++.so.6* /opt/native-libs/ && \
    cp -a /usr/lib/*/libgcc_s.so.1* /opt/native-libs/

FROM ${PYTHON_IMAGE} AS tts_deps
COPY services/asr-whisper/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/tts-venv && \
    /opt/tts-venv/bin/pip install --disable-pip-version-check --require-hashes --no-deps -r /tmp/requirements.txt
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt/tts-venv

FROM scratch AS orpheus_model
ADD --checksum=sha256:e72b7bbabfab1fe19772b54e805aab902d92e080d7dc3a4a46c7161eb95d7037 \
    https://huggingface.co/mradermacher/orpheus-3b-tts-multilingual-GGUF/resolve/c3f6b05d876c51cc9e2321d705e9a856b26304cc/orpheus-3b-tts-multilingual.Q4_K_M.gguf \
    /orpheus-3b-tts-multilingual.Q4_K_M.gguf

FROM scratch AS snac_model
ADD --checksum=sha256:9e2991fce96c3b49c508304e656052f4f6b860fe8432164fcd976eee195fd4f0 \
    https://huggingface.co/onnx-community/snac_24khz-ONNX/resolve/f317cdff7efb7b2a63148c9e68bbb0320fe629a1/onnx/decoder_model.onnx \
    /snac_24khz_decoder.onnx

FROM ${PYTHON_IMAGE} AS base
ARG ORPHEUS_REPO
ARG ORPHEUS_REVISION
ARG ORPHEUS_SHA256
ARG SNAC_ONNX_REPO
ARG SNAC_ONNX_REVISION
ARG SNAC_ONNX_SHA256
ARG LLAMA_CPP_IMAGE

LABEL org.opencontainers.image.title="ssra-orpheus-tts" \
      org.opencontainers.image.description="Orpheus-3B Multilingual Q4_K_M GGUF + SNAC 24 kHz ONNX CPU TTS server" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX" \
      org.opencontainers.image.licenses="NOASSERTION" \
      ai.ssra.tts.model.repo="${ORPHEUS_REPO}" \
      ai.ssra.tts.model.revision="${ORPHEUS_REVISION}" \
      ai.ssra.tts.model.sha256="${ORPHEUS_SHA256}" \
      ai.ssra.tts.model.license="Apache-2.0" \
      ai.ssra.tts.vocoder.repo="${SNAC_ONNX_REPO}" \
      ai.ssra.tts.vocoder.revision="${SNAC_ONNX_REVISION}" \
      ai.ssra.tts.vocoder.sha256="${SNAC_ONNX_SHA256}" \
      ai.ssra.tts.vocoder.license="MIT" \
      ai.ssra.llama.cpp.image="${LLAMA_CPP_IMAGE}"

RUN groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home --no-log-init ssra && \
    install -d -m 0750 -o 10001 -g 10001 /models /opt/llama-cpp /opt/models /tmp /opt/native-libs /usr/share/licenses/orpheus-tts /usr/share/licenses/snac-24khz

COPY --from=llama_unpack /opt/llama-cpp/ /opt/llama-cpp/
COPY --from=llama_cpu_runtime /usr/lib/*/libgomp.so.1* /opt/llama-cpp/
COPY --from=native_libs /opt/native-libs/ /opt/native-libs/
COPY --link --from=tts_deps /opt/tts-venv /opt/tts-venv
COPY --chown=10001:10001 LICENSE /usr/share/licenses/orpheus-tts/LICENSE
COPY --chown=10001:10001 services/tts-orpheus/LICENSE.snac-mit /usr/share/licenses/snac-24khz/LICENSE
COPY --chmod=0555 services/tts-orpheus/entrypoint.sh /usr/local/bin/orpheus-llama-serve
COPY --chown=10001:10001 services/tts-orpheus/server.py /srv/server.py

ENV PYTHONDONTWRITEBYTECODE=1 \
    ORT_DISABLE_TELEMETRY=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    LD_LIBRARY_PATH="/opt/llama-cpp:/opt/native-libs:/usr/local/lib" \
    OMP_WAIT_POLICY=PASSIVE \
    GOMP_SPINCOUNT=0 \
    ORPHEUS_REPO="${ORPHEUS_REPO}" \
    ORPHEUS_REVISION="${ORPHEUS_REVISION}" \
    ORPHEUS_SHA256="${ORPHEUS_SHA256}" \
    ORPHEUS_MODEL_PATH="/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf" \
    ORPHEUS_SERVER_BIN="/opt/llama-cpp/llama-server" \
    ORPHEUS_LLAMA_HOST="127.0.0.1" \
    ORPHEUS_LLAMA_PORT=8005 \
    SSRA_TTS_HOST="0.0.0.0" \
    SSRA_TTS_PORT=8100 \
    SSRA_TTS_LLAMA_HOST="127.0.0.1" \
    SSRA_TTS_LLAMA_PORT=8005 \
    SSRA_TTS_LLAMA_TIMEOUT_SECONDS=32 \
    SSRA_TTS_CHUNK_MAX_CHARS=auto \
    SSRA_TTS_SNAC_ONNX_PATH="/models/snac_24khz_decoder.onnx"

RUN LD_LIBRARY_PATH=/opt/llama-cpp:/opt/native-libs:/usr/local/lib ldd /opt/llama-cpp/llama-server > /tmp/llama-ldd.txt && \
    ! grep -q 'not found' /tmp/llama-ldd.txt
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt /usr/local /usr/lib

WORKDIR /srv
EXPOSE 8100
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=180s --retries=5 \
  CMD ["python", "-c", "import os,sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('SSRA_TTS_PORT','8100'), timeout=4).status == 200 else 1)"]
USER 10001:10001
CMD ["/bin/sh", "-c", "/usr/local/bin/orpheus-llama-serve & LP=$!; /opt/tts-venv/bin/python /srv/server.py & SP=$!; trap 'kill -TERM $SP $LP 2>/dev/null || true; wait $SP $LP 2>/dev/null || true; exit 0' TERM INT; while kill -0 $LP 2>/dev/null && kill -0 $SP 2>/dev/null; do sleep 1; done; EC=1; if ! kill -0 $SP 2>/dev/null; then wait $SP; EC=$?; fi; if ! kill -0 $LP 2>/dev/null; then wait $LP; LP_EC=$?; if [ $EC -eq 0 ]; then EC=$LP_EC; fi; fi; kill -TERM $SP $LP 2>/dev/null || true; wait $SP $LP 2>/dev/null || true; exit $EC"]

FROM base AS embedded
COPY --link --from=orpheus_model --chown=10001:10001 /orpheus-3b-tts-multilingual.Q4_K_M.gguf /opt/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf
COPY --link --from=snac_model --chown=10001:10001 /snac_24khz_decoder.onnx /opt/models/snac_24khz_decoder.onnx
ENV ORPHEUS_MODEL_PATH="/opt/models/orpheus-3b-tts-multilingual.Q4_K_M.gguf" \
    SSRA_TTS_SNAC_ONNX_PATH="/opt/models/snac_24khz_decoder.onnx"

FROM base AS runtime
