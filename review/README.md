# Testing LAME conversion

The optimized encoder should produce exactly the same MP3 as the original at the same settings. Test different quality settings separately. A smaller file from a different preset can sound different.

The tools here run outside the normal build. Use Bash on Linux x86-64 with Git, GNU Make, GCC or Clang, Python 3.9 or later and the usual LAME build tools. Install CMocka for the unit suite. The optional recording tests use FFmpeg and FFprobe. Keep private recordings and generated reports outside version control.

## Build the comparisons

From the repository root, choose a new scratch directory. The script builds the current release archive, reverses a source patch in a scratch copy, builds both versions and runs the applicable unit, export and MP3 comparisons. It never edits the checkout.

~~~bash
work=$(mktemp -d)
CC=gcc JOBS=4 bash review/prepare.sh "$work/base"
CC=gcc JOBS=4 bash review/prepare.sh "$work/step" --previous
base="$work/base"
step="$work/step"
~~~

The first comparison uses the [original import](https://github.com/Mainkill1/LAME/commit/ba3001342fd9290c687037e7080992bad04f99bc). The second uses the [first optimization pass](https://github.com/Mainkill1/LAME/commit/c8a3c4df4a183338c6a70269641cb69427994524). The two patches [conversion.patch](conversion.patch) and [followup.patch](followup.patch) each apply to their respective starting points independently. They cover the encoder, converter, build files and release tests. Update these snapshots when changing the corresponding source files.

Each pair runs [lametest.py](../test/lametest.py) with all seven option files. The script checks the number of complete MP3 matches against the number of nonempty lines. Inspect the build logs for skipped tests. To compare compilers, repeat both builds in new directories with `CC=clang`. Keep the compiler, flags and CPU selection fixed within each comparison.

## Check internal calculations and synthetic inputs

~~~bash
CC=gcc bash review/check_encoder.sh "$base"
CC=gcc bash review/check_resampler.sh "$base"
LAME="$base/candidate/frontend/lame" python3 -B misc/test_lame_batch.py
python3 -B review/test_quality.py
builds=("$base/original" "$step/original" "$base/candidate")
python3 -B review/synthetic/pcm.py "${builds[@]}"
python3 -B review/synthetic/options.py "${builds[@]}" --tiers none sse2
~~~

The internal checks exercise quantization, noise estimates, band peaks, Huffman coding, bit output and resampling. The [PCM tests](synthetic/pcm.py) use deterministic transients, noise, silence and short tails. The [options tests](synthetic/options.py) check vector selection, bitrates, channel modes and sample rates. Keep Python assertions enabled. The report tests use generated tables and require no recordings or scorer.

On a machine supporting SSE2, AVX2 and AVX-512, omit `--tiers` for the full options suite and run the [streaming tests](synthetic/streams.py). The latter compare public API calls, uneven input buffers, sample counts, gapless transitions and complete output files across all three builds.

~~~bash
python3 -B review/synthetic/streams.py "${builds[@]}"
python3 -B review/synthetic/folder.py "$base" "$step" > "$work/folder.csv"
~~~

The folder tests require FFmpeg with FLAC and libvorbis encoding. For the optional [precision sweep](check_precision.py), first check that your CPU supports **all** targets in the compiler flag list. The [dispatch tests](synthetic/dispatch.py) require QEMU.

## Measure conversion time

Set `media` to a directory containing local FLAC or Ogg Vorbis inputs with distinct names. The [CLI benchmark](benchmark.py) can check a range of presets with `top` or time one profile such as `V0`. The [folder benchmark](batch_bench.py) also includes decoding and scheduling. Each compares the outputs before reporting performance. Use an idle machine and inspect timing variation.

~~~bash
media=test-media
python3 -B review/benchmark.py "$base/original" "$base/candidate" "$media" top \
    --previous "$step/original" > "$work/comparisons.csv"
python3 -B review/benchmark.py "$base/original" "$base/candidate" "$media" V0 \
    --previous "$step/original" --cpu > "$work/encoder.csv"
python3 -B review/batch_bench.py "$base/original" "$base/candidate" "$media" V0 \
    --previous "$step/original" --baseline-converter "$step/original-source/misc/lame_batch.py" \
    -j 4 > "$work/batch.csv"
~~~

The library benchmark accepts `--driver "$base/api-bench"` with the `api-original` and `api-candidate` builds. Its in-memory timing excludes file decoding and ReplayGain analysis.

## Compare quality and size

Use 44.1 kHz stereo recordings, including at least one 16- or 24-bit FLAC. Install the `peaq` command from [GstPEAQ](https://github.com/HSU-ANT/gstpeaq) for scoring. The tests include Vorbis files in the size totals, but use only lossless references for quality scores. If your player accepts the original Vorbis files, keeping them avoids a second lossy encode.

The following commands retain temporary WAV and MP3 files. Allow enough disk space and keep the input list unchanged. Track numbers follow sorted path order. All settings are compared with the same `-V0` reference. A repeated reference checks that the measurements are stable.

~~~bash
profiles=(V0.5 V1 V2)
python3 -B review/size_quality.py "$base/candidate" "$media" --profiles "${profiles[@]}" \
    --keep "$work/tracks" -j 2 > "$work/tracks.csv"
for seconds in 6 12 24
do
    python3 -B review/quality_windows.py "$work/tracks" --profiles "${profiles[@]}" \
        --seconds "$seconds" -j 2 > "$work/windows-$seconds.csv"
done
python3 -B review/quality_report.py "$work/tracks.csv" "$work/windows-12.csv" \
    --extra-windows "$work/windows-6.csv" "$work/windows-24.csv" -o "$work/report"
python3 -B review/quality_plan.py "$work/tracks.csv" "$work"/windows-{6,12,24}.csv \
    --profiles "${profiles[@]}" > "$work/selection.csv"
~~~

Open `$work/report/compare.html` locally. The chart shows sizes and scores for each setting and lets you change the passage length. Use recordings long enough to produce multiple passages at each length. For a single length, omit `--extra-windows`. A passage is flagged if either model's score falls by more than 0.050 relative to `-V0`. This uses the [project's comparison threshold](../doc/maintainer-quality.md) as a screening rule. A clean screen cannot establish that two encodes sound the same.

The [selector](quality_plan.py) suggests the smallest candidate that meets the threshold on the whole track and every supplied passage. It keeps `-V0` when no smaller file qualifies. Try additional fractional settings near `-V0` using the same profile list in each command. Use `--help` to list the supported profiles.

## Listen blind

Use the command in the chart or choose a track, start time and quality. This example compares `-V0` with `-V0.5` on the first input. With a lossless input, add `--source` to use the FLAC as the reference.

~~~bash
python3 -B review/listen.py "$base/candidate" "$media" 1 -V0.5 --start 0 \
    --seconds 6 -o "$work/listen.html"
~~~

Open the private HTML file in a browser. It contains actual audio. Keep it local. The test matches levels and aligns the decoded clips before assigning A and B randomly. Identify X on each trial. Correct identification tests whether a difference is detectable under those listening conditions. It does not establish a preference.

The [experimental packer](compact.c) and its [verification driver](compact_check.py) investigate alternative Huffman choices and frame sizes with unchanged quantized audio. They use a separate GNU linker build and two decoder checks. They are excluded from the normal encoder and conversion commands.
