#!/usr/bin/env bash
# Exercise private helpers without adding exports to libmp3lame.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "Usage: CC=gcc bash review/check_encoder.sh BUILD_DIRECTORY" >&2
    exit 2
fi
review=$(cd "$(dirname "$0")" && pwd -P)
work=$(cd "$1" && pwd -P)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

compile_check() {
    local label=$1 test=$2
    local build=$work/$label src=$work/source
    if [[ $label == original ]]; then src=$work/original-source; fi
    "${CC:-cc}" -O3 -ffast-math -Wall -DHAVE_CONFIG_H -I"$build" \
        -I"$src/include" -I"$src/libmp3lame" "$review/${test}_check.c" \
        "$build/libmp3lame/.libs/libmp3lame.a" -lm -o "$scratch/$test"
}

for label in original candidate; do
    compile_check "$label" huffman
    "$scratch/huffman" >"$scratch/$label.regions"
    test -s "$scratch/$label.regions"
done
cmp "$scratch/original.regions" "$scratch/candidate.regions"
echo "Identical Huffman region decisions"
for test in bitstream noise amplification; do
    compile_check candidate "$test"
    "$scratch/$test"
done
bash "$review/check_resampler.sh" "$work"
LAME="$work/candidate/frontend/lame" python3 -B "$review/../misc/test_lame_batch.py"
