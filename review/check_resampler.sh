#!/usr/bin/env bash
# Compare pre-quantization output using the two trees built by prepare.sh.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "Usage: bash review/check_resampler.sh BUILD_DIRECTORY" >&2
    exit 2
fi
review=$(cd "$(dirname "$0")" && pwd -P)
work=$(cd "$1" && pwd -P)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
for label in original candidate; do
    src=$work/original-source
    if [[ ! -d $src ]]; then src=$review/..; fi
    if [[ $label == candidate ]]; then src=$work/source; fi
    build=$work/$label
    "${CC:-cc}" -O2 -DHAVE_CONFIG_H -I"$build" -I"$src/include" -I"$src/libmp3lame" \
        "$review/resample_check.c" "$build/libmp3lame/.libs/libmp3lame.a" \
        -Wl,--wrap=calloc -lm -o "$scratch/$label"
    "$scratch/$label" >"$scratch/$label.pcm" 2>"$scratch/$label.log" || {
        tail -12 "$scratch/$label.log" >&2
        exit 1
    }
    test -s "$scratch/$label.pcm"
    "$scratch/$label" --wide >"$scratch/$label.wide" 2>"$scratch/$label.rates" || {
        tail -12 "$scratch/$label.rates" >&2
        exit 1
    }
    echo "$label"
    grep -E '^(state=|[0-9]+ -> )' "$scratch/$label.log"
done
cmp "$scratch/original.pcm" "$scratch/candidate.pcm"
awk '/calls=/ { ++n; if ($6 != ($1 != $3 ? "calls=1" : "calls=0")) bad=1 }
     END { if (bad || n != 27) exit 1 }' "$scratch/candidate.log"
cmp "$scratch/original.wide" "$scratch/candidate.wide"
awk '/calls=/ { ++n; if ($6 != ($1 != $3 ? "calls=1" : "calls=0")) bad=1 }
     END { if (bad || n != 486) exit 1 }' "$scratch/candidate.rates"
echo "Identical PCM, call boundaries and time state with expected allocations across 513 cases"
