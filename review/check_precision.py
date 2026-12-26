"""Check the resampler in three revisions under x86-64 compiler and CPU settings."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import filecmp
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


# Extra flags after the normal release flags. This sweep requires a machine
# capable of running every listed target, including x86-64-v4 and Zen 4.
FLAGS = (
    "", "-march=native", "-DNDEBUG", "-DNDEBUG -march=native", "-march=x86-64-v3",
    "-march=x86-64-v4", "-O2", "-march=haswell", "-march=skylake", "-march=znver3",
    "-march=native -fno-fast-math", "-O2 -march=native", "-march=native -ffp-contract=off",
    "-O1", "-Os", "-O3 -fno-fast-math", "-O3 -ffp-contract=off", "-march=native -mtune=native",
    "-O2 -DNDEBUG", "-O2 -DNDEBUG -march=native", "-march=nehalem", "-march=sandybridge",
    "-march=ivybridge", "-mavx2", "-mavx", "-msse4.2", "-march=skylake-avx512",
    "-march=alderlake", "-march=znver2", "-march=native -mno-fma", "-march=znver4",
    "-march=x86-64-v2", "-O0", "-Os -march=native", "-funroll-loops", "-O2 -msse4.1",
    "-O3 -fno-tree-vectorize", "-O3 -fno-fast-math -ffp-contract=off", "-O3 -fno-unroll-loops",
    "-march=native -ffp-contract=off -fno-unroll-loops",
)


def capture(cc, tree, build, flags, dest):
    """Recompile util.c and link its own revision's remaining static library."""
    test = Path(__file__).resolve().with_name("resample_check.c")
    obj, exe = dest.parent / "util.o", dest.parent / "probe"
    args = [cc, "-std=gnu23", "-DHAVE_CONFIG_H", "-I", build, "-I", tree / "include",
            "-I", tree / "libmp3lame", "-I", tree]
    subprocess.run([*args, "-O3", "-ffast-math", "-fno-semantic-interposition", "-fPIC", "-g",
                    *flags.split(), "-c", tree / "libmp3lame/util.c", "-o", obj], check=True)
    subprocess.run([*args, "-O2", test, obj, build / "libmp3lame/.libs/libmp3lame.a",
                    "-Wl,--wrap=calloc", "-lm", "-o", exe], check=True)
    with dest.open("wb") as trace:
        for options, expected in (([], 27), (["--wide"], 486)):
            result = subprocess.run([exe, *options], check=True, stdout=trace, stderr=subprocess.PIPE)
            if result.stderr.count(b"calls=") != expected:
                raise RuntimeError(f"Unexpected call summary from {tree} with {flags}")
    if not dest.stat().st_size:
        raise RuntimeError(f"Empty trace for {flags}")


def check(args, flags):
    """Compare every call's input and output counts, fractional time and samples."""
    trees = [(args.base / "original-source", args.base / "original"),
             (args.previous / "original-source", args.previous / "original"),
             (args.base / "source", args.base / "candidate")]
    with TemporaryDirectory() as temp:
        traces = [Path(temp) / name for name in ("original", "previous", "candidate")]
        for (src, build), dest in zip(trees, traces):
            capture(args.cc, src, build, flags, dest)
            if dest != traces[0] and not filecmp.cmp(traces[0], dest, shallow=False):
                raise RuntimeError(f"Different {dest.name} trace with {args.cc} {flags}")
        return args.cc, flags, 513, traces[0].stat().st_size, 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="directory from prepare.sh")
    parser.add_argument("previous", type=Path, help="directory from prepare.sh --previous")
    parser.add_argument("--cc", choices=("gcc", "clang"), required=True)
    parser.add_argument("-j", "--jobs", type=int, default=2)
    args = parser.parse_args()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("compiler", "extra_flags", "cases", "trace_bytes", "all_three_identical"))
    with ThreadPoolExecutor(args.jobs) as pool:
        for row in pool.map(lambda flags: check(args, flags), FLAGS):
            writer.writerow(row)
            sys.stdout.flush()


if __name__ == "__main__":
    main()
