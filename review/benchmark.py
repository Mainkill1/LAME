"""Compare two or three Linux LAME builds on local FLAC and Ogg Vorbis recordings."""
import argparse
import csv
from hashlib import sha256
from itertools import combinations, permutations
import json
import math
import os
from pathlib import Path
from statistics import mean, stdev
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


MODES = {
    "native": ["-V2"],
    "cbr": ["-b", "128"],
    "low": ["-b", "64", "--resample", "22.05"],
    "up": ["-V2", "--resample", "48"],
}
VERIFY = {
    **MODES,
    "v0": ["-V0"],
    "abr": ["--abr", "96"],
    "down": ["-V2", "--resample", "32"],
    "mono": ["-m", "m", "-V3", "--resample", "32"],
}
PROFILES = {
    "preset": ["--preset", "extreme"],
    "vbr_old": ["--vbr-old", "-V2"],
    "max_cbr": ["-b", "320", "-q0"],
    "no_reservoir": ["-b", "192", "--nores", "-p"],
    "mpeg2": ["--abr", "72", "--resample", "24"],
    "mpeg25": ["-b", "32", "--resample", "8", "-m", "m"],
    "low_vbr": ["-V9", "--resample", "11.025"],
    "up_abr": ["--abr", "160", "--resample", "48"],
}
VECTORS = {
    f"{tier}_{name}": ["--vector", tier, *MODES[name]]
    for tier in ("none", "sse2", "avx2", "avx512") for name in ("native", "cbr", "low")
}
QUALITIES = {f"v{i}": [f"-V{i}"] for i in range(10) if i not in (0, 2)}
TOP = {f"V{i / 8:g}": [f"-V{i / 8:g}"] for i in range(17)}
# Fill in the small steps nearest the maximum-quality setting.
TOP.update({f"V{i / 16:g}": [f"-V{i / 16:g}"] for i in (1, 3, 5)})
# The normal lowpass starts to engage between 0.43 and 0.4375 at 44.1 kHz.
# Check both sides and record explicit filter overrides as separate experiments.
TOP.update({"V0.4": ["-V0.4"], "V0.43": ["-V0.43"]})
TOP.update({name + "_full": [*TOP[name], "--lowpass", "-1"]
            for name in ("V0.5", "V0.75", "V1")})
TOP["old_full"] = ["--vbr-old", "-V0", "--lowpass", "-1"]
TOP.update({"q0": ["-V0", "-q0"], "old": ["--vbr-old", "-V0"]})
TOP["old_q0"] = [*TOP["old"], "-q0"]
TOP["old_q0_full"] = [*TOP["old_full"], "-q0"]
# Isolate high-frequency trade-offs at a fixed VBR setting.
TOP.update({f"V0_lp{khz}": ["-V0", "--lowpass", khz] for khz in ("21", "20", "19.5", "19")})
TOP["V0_y"] = ["-V0", "-Y"]
TOP.update({f"{name}_lp{khz}": [*TOP[name], "--lowpass", khz]
            for name in ("V0.125", "V0.25", "V0.375", "V0.5")
            for khz in ("21", "20", "19.5")})
CHECKS = {"verify": VERIFY, "profiles": PROFILES, "vectors": VECTORS,
          "qualities": QUALITIES, "top": TOP}
FLAGS = {**VERIFY, **PROFILES, **VECTORS, **QUALITIES, **TOP}
PAIRS = 12


def probe(source):
    """Read the first audio stream's properties without decoding the track."""
    details = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-of", "json",
        "-show_entries", "stream=codec_name,sample_rate,channels,bits_per_raw_sample,duration",
        source,
    ])
    streams = json.loads(details).get("streams")
    if not streams:
        raise ValueError(f"No audio stream in {source}")
    return streams[0]


def decoder_command(source, info, api=False):
    """Keep sample rate, channels and native FLAC or Vorbis decode precision."""
    if info["codec_name"] == "vorbis":
        fmt = "pcm_f32le"
    elif info["codec_name"] == "flac":
        fmt = {"16": "pcm_s16le", "24": "pcm_s24le"}.get(info.get("bits_per_raw_sample"))
        if not fmt:
            raise ValueError(f"Expected 16-bit or 24-bit FLAC in {source}")
    else:
        raise ValueError(f"Unsupported codec in {source}")
    options = ["-c:a", fmt]
    if api:
        if info["sample_rate"] != "44100" or info["channels"] != 2 or sys.byteorder != "little":
            raise ValueError("The API driver expects stereo at 44.1 kHz and a little-endian host")
        options = ["-c:a", "pcm_f32le", "-f", "f32le"]
    return [
        "ffmpeg", "-nostdin", "-n", "-v", "error", "-xerror", "-threads", "1", "-i", source,
        "-map", "0:a:0", "-map_metadata", "-1", *options, "-fflags", "+bitexact",
    ]


def decode(source, dest, api):
    """Decode once per track, outside the timing interval."""
    subprocess.run([*decoder_command(source, probe(source), api), dest], check=True)


def encoder(build, driver):
    """Run the selected binary with the shared library from this build tree."""
    lib = build / "libmp3lame/.libs"
    binary = driver or (build / "frontend/.libs/lame")
    if not (lib / "libmp3lame.so.0").is_file() or not os.access(binary, os.X_OK):
        raise SystemExit(f"Missing shared LAME build or executable for {build}")
    env = os.environ.copy()
    previous = env.get("LD_LIBRARY_PATH")
    env["LD_LIBRARY_PATH"] = str(lib) + (os.pathsep + previous if previous else "")
    return binary, env


def run(program, pcm, out, mode, api):
    """Measure the CLI wall time or read the in-memory timer from the C driver."""
    binary, env = program
    out.unlink(missing_ok=True)
    if api:
        elapsed = float(subprocess.check_output([binary, mode, pcm, out], env=env))
    else:
        args = [binary, "--quiet", *FLAGS[mode], pcm, out]
        start = perf_counter()
        subprocess.run(args, env=env, check=True)
        elapsed = perf_counter() - start
    if not out.stat().st_size or not math.isfinite(elapsed) or elapsed <= 0:
        raise RuntimeError(f"Invalid timing or empty output from {binary}")
    return elapsed


def summarize(totals):
    """Return mean corpus times, mean paired savings, 95% half-width and max CV."""
    old, new = zip(*totals)
    change = [100 * (1 - y / x) for x, y in totals]
    # Paired Student t interval for 12 observations, with 11 degrees of freedom.
    margin = 2.200985 * stdev(change) / PAIRS**0.5
    cv = max(stdev(x) / mean(x) for x in (old, new)) * 100
    return mean(old), mean(new), mean(change), margin, cv


def build_list(args, parser):
    """Require a separate shared library for each revision being compared."""
    builds = [args.original, args.candidate]
    if args.previous:
        builds.insert(1, args.previous)
    libs = [b / "libmp3lame/.libs/libmp3lame.so.0" for b in builds]
    if any(a.is_file() and b.is_file() and a.samefile(b) for a, b in combinations(libs, 2)):
        parser.error("Specify different builds")
    return [b.resolve() for b in builds]


def child_cpu():
    """Read user and kernel time charged to completed child processes on Linux."""
    import resource
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def compare(builds, sources, mode, driver, work, collect_cpu=False):
    """Balance build order and compare every complete MP3, including its tags."""
    encoders = [encoder(b, driver) for b in builds]
    labels = ("old", "new") if len(builds) == 2 else ("old", "previous", "new")
    out = [work / f"{label}.mp3" for label in labels]
    orders = list(permutations(range(len(builds))))
    totals = [[0.0] * len(builds) for _ in range(PAIRS)]
    writer = csv.writer(sys.stdout, lineterminator="\n")
    verify = mode in CHECKS
    if verify:
        writer.writerow(("file_index", "setting", "mp3_bytes", "identical"))
    else:
        columns = [f"{x}_cpu_seconds" for x in labels] if collect_cpu else []
        writer.writerow(["file_index", "pair", *(f"{x}_seconds" for x in labels),
                         *columns, "mp3_bytes"])
    for i, src in enumerate(sources, start=1):
        pcm = work / ("source.f32" if driver else "source.wav")
        decode(src, pcm, driver)
        expected = None
        trials = list(CHECKS[mode]) if verify else [mode] * (PAIRS + 1)
        for rep, setting in enumerate(trials):
            seconds = [0.0] * len(builds)
            cpu = [0.0] * len(builds) if collect_cpu else []
            for side in orders[(rep + i - 1) % len(orders)]:
                if collect_cpu:
                    before = child_cpu()
                seconds[side] = run(encoders[side], pcm, out[side], setting, driver)
                if collect_cpu:
                    # Each benchmark process has exactly one active child here.
                    cpu[side] = child_cpu() - before
                    if not math.isfinite(cpu[side]) or cpu[side] <= 0:
                        raise RuntimeError("Could not measure encoder CPU time")
            old = out[0].read_bytes()
            if any(old != other.read_bytes() for other in out[1:]):
                raise RuntimeError(f"Different MP3 on track {i}, setting {setting}, pair {rep}")
            if verify:
                writer.writerow((i, setting, len(old), 1))
                continue
            digest = sha256(old).digest()
            if expected is not None and digest != expected:
                raise RuntimeError(f"Run-to-run variation on track {i}")
            expected = digest
            if rep:
                writer.writerow((i, rep, *seconds, *cpu, len(old)))
                for side, t in enumerate(seconds):
                    totals[rep - 1][side] += t
        sys.stdout.flush()
        pcm.unlink()
    if verify:
        print(f"{len(sources) * len(CHECKS[mode])} complete MP3s identical", file=sys.stderr)
    else:
        for side, label in enumerate(labels[:-1]):
            old, new, change, margin, cv = summarize([(row[side], row[-1]) for row in totals])
            print("API" if driver else "CLI", " ".join(FLAGS[mode]), f"vs {label}",
                  f"{len(sources)} tracks, {PAIRS} pairs after warmup, MP3s identical",
                  f"{old:.4f}s -> {new:.4f}s, time saved {change:.2f}% "
                  f"+/- {margin:.2f} pp, max CV {cv:.2f}%", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("media", type=Path)
    parser.add_argument("mode", choices=[*FLAGS, *CHECKS])
    parser.add_argument("--previous", type=Path, help="also measure an intermediate build")
    parser.add_argument("--driver", type=Path, help="compiled api_bench.c for native or cbr")
    parser.add_argument("--cpu", action="store_true",
                        help="include CPU seconds in the CSV for a timed CLI setting")
    args = parser.parse_args()
    if args.cpu and (args.driver or args.mode in CHECKS):
        parser.error("--cpu requires a single timed CLI setting")
    if args.driver and args.mode not in ("native", "cbr"):
        parser.error("The API driver supports native and cbr")
    builds = build_list(args, parser)
    files = sorted(f for f in args.media.resolve().iterdir()
                   if f.is_file() and f.suffix.lower() in {".flac", ".ogg"})
    if not files:
        parser.error("No FLAC or Ogg files found")
    with TemporaryDirectory() as temp:
        compare(builds, files, args.mode, args.driver and args.driver.resolve(), Path(temp), args.cpu)


if __name__ == "__main__":
    main()
