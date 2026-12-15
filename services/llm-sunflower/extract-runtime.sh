#!/bin/sh
# Extract only llama-server and the CPU shared libraries from the hash-pinned upstream archive.
set -eu

archive="${1:?usage: extract-runtime.sh ARCHIVE OUTPUT_DIR}"
output="${2:?usage: extract-runtime.sh ARCHIVE OUTPUT_DIR}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT HUP INT TERM

tar -xzf "$archive" -C "$work"
source_dir="$work/llama-b12464"
test -x "$source_dir/llama-server"
mkdir -p "$output"
cp -a "$source_dir/llama-server" "$output/llama-server"

for pattern in \
  'libggml*.so*' \
  'libllama-common.so*' \
  'libllama.so*' \
  'libllama-server-impl.so*' \
  'libmtmd.so*'; do
  # The pinned Ubuntu x64 archive contains only CPU backends; preserve soname symlinks.
  for library in "$source_dir"/$pattern; do
    [ -e "$library" ] || continue
    cp -a "$library" "$output/"
  done
done

test -s "$output/llama-server"
test -n "$(find "$output" -maxdepth 1 -name 'libggml-cpu-*.so*' -print -quit)"
