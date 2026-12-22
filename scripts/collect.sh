#!/usr/bin/env bash
# Copy what a sandboxed command wrote into a fresh directory for upload (ADR-0025).
#
#   scripts/collect.sh "$RUNNER_TEMP/eg-runs" "$RUNNER_TEMP/eg-upload"
#
# The sandbox user owns SRC, so SRC could hold a symlink or hard link to a runner file. Upload
# steps run as the runner user and follow symlinks, so they could publish
# `/proc/self/environ` or a credential file. Run this only after sandbox.sh has returned, when
# every sandbox process is dead. It refuses anything but plain directories and regular files
# with a single link, and copies nothing if it finds one, or if SRC holds over 10,000 files or
# 512 MiB.
set -euo pipefail
[ "$#" -eq 2 ] || { echo "usage: $0 SRC DEST" >&2; exit 2; }
src="$1"
dest="$2"
mkdir -p "$dest"
[ -d "$src" ] || exit 0
odd="$(find "$src" -mindepth 1 \( -type l -o \( -type f -links +1 \) -o \
  \( ! -type f ! -type d \) \) -print -quit)"
if [ -n "$odd" ]; then
  echo "collect.sh: refusing to upload $src: $odd is not a plain file or directory" >&2
  exit 1
fi
MAX_FILES=10000
MAX_BYTES=$((512 * 1024 * 1024))
files="$(find "$src" -type f | wc -l)"
bytes="$(du -sb "$src" | cut -f1)"
if [ "$files" -gt "$MAX_FILES" ] || [ "$bytes" -gt "$MAX_BYTES" ]; then
  echo "collect.sh: refusing to upload $src: $files files, $bytes bytes" >&2
  exit 1
fi
cp -R --no-preserve=ownership "$src/." "$dest/"
