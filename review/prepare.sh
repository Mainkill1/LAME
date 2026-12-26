#!/usr/bin/env bash
# Prepare both sides from the distribution in scratch space. Never patch the checkout.
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 || -z $1 || (${2:-} && $2 != --history && $2 != --previous) ]]; then
    echo "Usage: CC=gcc bash review/prepare.sh NEW_DIRECTORY [--previous | --history]" >&2
    exit 2
fi
review=$(cd "$(dirname "$0")" && pwd -P)
root=$(cd "$review/.." && pwd -P)
mkdir -- "$1"
work=$(cd "$1" && pwd -P)
mkdir "$work"/{distribution,original,original-source,candidate,source,options}
mode=${2:-}
delta=$review/conversion.patch
if [[ $mode == --previous ]]; then delta=$review/followup.patch; fi
export CC=${CC:-cc}
jobs=${JOBS:-4}
common=(--disable-decoder CFLAGS=-g)
if command -v pkg-config >/dev/null && pkg-config --exists cmocka; then
    common+=(--enable-unit-tests)
else
    echo "CMocka unavailable. Skipping make check. The MP3 comparisons will still run." >&2
fi

run_logged() {
    local log=$1
    shift
    if ! "$@" >"$log" 2>&1; then
        echo "Failed $* in $PWD. See $log" >&2
        tail -30 "$log" >&2
        return 1
    fi
}

build_cli() (
    local label=$1 src=$2
    cd "$work/$label"
    echo "Building $label with $CC"
    run_logged configure.log "$src/configure" "${common[@]}"
    run_logged build.log make -j"$jobs"
    if [[ " ${common[*]} " == *" --enable-unit-tests "* ]]; then
        run_logged check.log make -j"$jobs" check
        grep -E '^# (TOTAL|PASS|SKIP|FAIL):' check.log
        grep -Eq '^# PASS: +[1-9]' check.log
    fi
    run_logged abi.log make abicheck
    grep -E 'SKIP |Summary:' abi.log
)

(
    cd "$work/distribution"
    run_logged configure.log "$root/configure" "${common[@]}"
    run_logged dist.log make dist
    tar -xzf lame-4.1.tar.gz --strip-components=1 -C "$work/source"
)
cp -R "$work/source/." "$work/original-source"
export GIT_CEILING_DIRECTORIES=$work
(
    cd "$work/original-source"
    # Reversing the measured encoder changes also restores upstream whitespace.
    git apply --whitespace=nowarn --check -R "$delta"
    git apply --whitespace=nowarn -R "$delta"
)
if [[ $mode == --history ]]; then
    (
        cd "$work/source"
        git apply --whitespace=nowarn -R "$review/conversion.patch"
        for change in "$review"/patches/*.patch; do
            git apply --check --whitespace=error-all "$change"
            git apply --whitespace=error-all "$change"
        done
        test -f test/unit/test_lametest.sh
    )
fi
build_cli original "$work/original-source"
build_cli candidate "$work/source"

# The comparison tool leaves MP3s next to its input. Use a scratch copy.
(
    cd "$work/options"
    cp "$root/testcase.wav" input.wav
    total=0
    for options in "$root"/test/*.op; do
        log=$(basename "$options").log
        run_logged "$log" python3 "$work/source/test/lametest.py" "$options" input.wav \
            "$work/original/frontend/lame" "$work/candidate/frontend/lame"
        expected=$(grep -c '[^[:space:]]' "$options")
        actual=$(grep -c '^output identical:' "$log")
        [[ $expected -gt 0 && $expected -eq $actual ]]
        echo "$(basename "$options")  $actual identical"
        total=$((total + actual))
    done
    [[ $total -gt 0 ]]
    echo "$total complete MP3 matches"
)

# Reproduce the encoder-only shared-library configuration separately.
for label in original candidate; do
    src=$work/original-source
    if [[ $label == candidate ]]; then src=$work/source; fi
    mkdir "$work/api-$label"
    (
        cd "$work/api-$label"
        run_logged configure.log "$src/configure" --disable-static --disable-decoder \
            --disable-frontend --disable-analyzer-hooks CFLAGS=-g
        run_logged build.log make -j"$jobs"
        test -f libmp3lame/.libs/libmp3lame.so.0
    )
done
"$CC" -O2 -std=c17 -I"$root/include" "$review/api_bench.c" \
    -L"$work/api-original/libmp3lame/.libs" -lmp3lame -o "$work/api-bench"
echo "Prepared both Linux builds in $work"
