#!/bin/sh
# Fail the image build if any GPU runtime library or GPU Python package is present.
#
# Every image this repository publishes is CPU-only (ADR-032): no CUDA, cuDNN, NCCL, ROCm/HIP,
# Intel XPU or Triton libraries. Pass the directories to scan (default: /opt /usr/local /usr/lib).
# Names only; it does not read file contents, so it is fast enough to run on every build.
set -eu
[ "$#" -gt 0 ] || set -- /opt /usr/local /usr/lib

libs="$(find "$@" \( -type f -o -type l \) \( \
    -iname 'libcuda*' -o -iname 'libcudart*' -o -iname 'libcublas*' -o -iname 'libcudnn*' \
    -o -iname 'libcufft*' -o -iname 'libcurand*' -o -iname 'libcusparse*' -o -iname 'libcusolver*' \
    -o -iname 'libcupti*' -o -iname 'libnccl*' -o -iname 'libnvjpeg*' -o -iname 'libnvrtc*' \
    -o -iname 'libnvJitLink*' -o -iname 'libnvToolsExt*' -o -iname 'libnvidia*' \
    -o -iname '*_cuda[0-9]*.so*' -o -iname '*_rocm[0-9]*.so*' -o -iname '*_xpu[0-9]*.so*' \
    -o -iname 'libamdhip*' -o -iname 'libhip*' -o -iname 'librocm*' -o -iname 'libtorch_cuda*' \
  \) -print 2>/dev/null || true)"
pkgs="$(find "$@" -type d \( -path '*/site-packages/nvidia' -o -path '*/site-packages/nvidia_*' \
    -o -path '*/site-packages/triton' -o -path '*/site-packages/triton-*' \) -prune -print 2>/dev/null || true)"

if [ -n "${libs}${pkgs}" ]; then
  echo "ERROR: GPU libraries found in a CPU-only image:" >&2
  printf '%s\n' "${libs}" "${pkgs}" | sed '/^$/d' >&2
  exit 1
fi
echo "CPU-only check passed: no CUDA/ROCm/XPU/Triton libraries under $*" >&2
