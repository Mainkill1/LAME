#!/bin/sh
# Exercise the comparison script with the built encoder and a single option.
set -eu
: "${abs_top_builddir:?}" "${abs_top_srcdir:?}"
command -v python3 >/dev/null 2>&1 || { echo "SKIP no python3"; exit 77; }
lame=$abs_top_builddir/frontend/lame
test -x "$lame" || lame=$lame.exe
test -x "$lame"
script=$abs_top_srcdir/test/lametest.py
work=$(mktemp -d ./test_lametest.XXXXXX)
trap 'rm -rf "$work"' EXIT HUP INT TERM
(
    cd "$work"
    cat "$abs_top_srcdir/testcase.wav" >input.wav
    printf '%s\n' '-V2' >test.op
    rc=0
    python3 "$script" -m test.op input.wav "$lame"
    test -s input.test.op.1ref.mp3
    cp input.test.op.1ref.mp3 check-source.mp3
    python3 "$script" test.op input.wav "$lame"
    printf '%s\n' '-b 128 -t' >test.op
    python3 "$script" test.op input.wav "$lame" "$lame"
    if ! cmp -s check-source.mp3 input.test.op.1ref.mp3; then
        echo "FAIL two-build comparison changed the saved reference"
        rc=1
    fi
    if python3 "$script" test.op input.wav "$lame"; then
        echo "FAIL the reference has a different bitrate and tag"
        rc=1
    fi
    printf '%s\n' '-V2' >test.op

    # Some builds cannot decode. Others replace .mp3 with .wav by default.
    if "$lame" --quiet --decode input.test.op.1ref.mp3 check.wav; then
        if ! python3 "$script" -w test.op input.wav "$lame" "$lame"; then
            echo "FAIL comparing two successful decodes"
            rc=1
        fi
    fi
    # A failed decode must never compare stale output left by a prior run.
    cp input.wav input.test.op.1.mp3.wav
    cp input.wav input.test.op.1ref.mp3.wav
    : >input.test.op.1ref.mp3
    if python3 "$script" -w test.op input.wav "$lame"; then
        echo "FAIL a missing stream passed the decoded comparison"
        rc=1
    fi

    # LAME can finish a partial MP3 before returning an error. Use raw stereo
    # samples ending with a single left channel to exercise this path.
    printf '%s\n' '-r -m s --bitwidth 16' >test.op
    printf '\000\000' >>input.wav
    if ! "$lame" --quiet -r -m s --bitwidth 16 input.wav partial.mp3 && test -s partial.mp3; then
        if python3 "$script" test.op input.wav "$lame" "$lame"; then
            echo "FAIL two failed encodes with matching output passed"
            rc=1
        fi
    fi

    printf '%s\n' '--invalid-option-for-this-test' >test.op
    cp check-source.mp3 input.test.op.1ref.mp3
    if python3 "$script" -m test.op input.wav "$lame"; then
        echo "FAIL failed reference generation returned success"
        rc=1
    fi
    if ! cmp -s check-source.mp3 input.test.op.1ref.mp3; then
        echo "FAIL failed reference generation replaced a good reference"
        rc=1
    fi
    if python3 "$script" test.op input.wav "$lame" missing-encoder; then
        echo "FAIL a missing encoder passed"
        rc=1
    fi
    : >test.op
    if python3 "$script" test.op input.wav "$lame" "$lame"; then
        echo "FAIL empty test set passed"
        rc=1
    fi
    exit "$rc"
)
