"""Time complete serial and parallel folder conversions. Compare every MP3."""
import argparse
import csv
import filecmp
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmark import MODES, PAIRS, TOP, build_list, decode, encoder, run, summarize


# Only the numeric -V flags in the quality study are accepted by the converter.
BATCH_MODES = {**MODES, **{k: v for k, v in TOP.items() if v == ["-" + k]}}


def compare(builds, media, mode, jobs, scratch, baseline_converter=None):
    """Include process startup, probing, decoding and finalizing output in each run."""
    inputs = sorted(p for p in media.iterdir()
                    if p.is_file() and p.suffix.lower() in (".flac", ".ogg"))
    if not inputs:
        raise ValueError("No FLAC or Ogg files")
    cli = [build / "frontend/lame" for build in builds]
    original = encoder(builds[0], None)
    references = {}
    for track in inputs:
        name = track.stem + ".mp3"
        if name in references:
            raise ValueError(f"Duplicate destination {name}")
        ref = scratch / name
        pcm = scratch / "input.wav"
        decode(track, pcm, api=False)
        run(original, pcm, ref, mode, api=False)
        pcm.unlink()
        references[name] = ref

    sizes = sum(ref.stat().st_size for ref in references.values())
    converter = Path(__file__).resolve().parent.parent / "misc/lame_batch.py"
    labels = ("old", "new") if len(builds) == 2 else ("old", "previous", "new")
    tools = [baseline_converter or converter] * (len(builds) - 1) + [converter]
    commands = [(script, binary, workers) for workers in (1, jobs)
                for script, binary in zip(tools, cli)]
    names = [f"{label}_{workers}" for workers in (1, jobs) for label in labels]
    # Each command follows every other once per cycle of four or six runs.
    order = (0, 1, 3, 2) if len(builds) == 2 else (0, 1, 5, 2, 4, 3)
    rows = []
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("pair", *names, "mp3_bytes"))
    for rep in range(PAIRS + 1):
        elapsed = [0.0] * len(commands)
        for position in order:
            index = (position + rep) % len(commands)
            script, binary, workers = commands[index]
            with TemporaryDirectory(dir=scratch) as directory:
                dest = Path(directory)
                args = [sys.executable, "-B", script, "--encoder", binary,
                        "-j", str(workers), "-o", dest, *BATCH_MODES[mode], *inputs]
                start = perf_counter()
                subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
                elapsed[index] = perf_counter() - start
                if {p.name for p in dest.iterdir()} != set(references):
                    raise ValueError(f"Unexpected file set from {binary}")
                for name, ref in references.items():
                    if not filecmp.cmp(ref, dest / name, shallow=False):
                        raise ValueError(f"Different output for {name} from {binary}")
        if rep:
            rows.append(elapsed)
            writer.writerow([rep, *(f"{t:.7f}" for t in elapsed), sizes])
            sys.stdout.flush()

    n = len(builds)
    comparisons = [(i + offset, n - 1 + offset) for offset in (0, n) for i in range(n - 1)]
    for old, new in [*comparisons, (0, len(commands) - 1)]:
        pairs = [(row[old], row[new]) for row in rows]
        a, b, saved, margin, cv = summarize(pairs)
        print(f"{names[old]} → {names[new]}, {a:.3f}s → {b:.3f}s, "
              f"{a/b:.2f}x, {saved:.2f} ± {margin:.2f}% less time, max CV {cv:.2f}%",
              file=sys.stderr)


def main():
    """Parse an existing Linux build pair and a folder of local recordings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("media", type=Path)
    parser.add_argument("mode", choices=BATCH_MODES)
    parser.add_argument("--previous", type=Path, help="also measure an intermediate build")
    parser.add_argument("--baseline-converter", type=Path,
                        help="run the old and previous builds through an earlier converter")
    parser.add_argument("-j", "--jobs", type=int, default=8)
    args = parser.parse_args()
    if args.jobs < 2:
        parser.error("Choose at least two jobs for parallel timing")
    builds = build_list(args, parser)
    if args.baseline_converter and not args.baseline_converter.is_file():
        parser.error("Missing baseline converter")
    with TemporaryDirectory() as temp:
        compare(builds, args.media.resolve(), args.mode, args.jobs, Path(temp),
                args.baseline_converter)


if __name__ == "__main__":
    main()
