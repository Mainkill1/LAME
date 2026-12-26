"""Test automatic x86 dispatch on restricted CPU models using QEMU user mode.

Run with three standard Linux builds. This measures correctness only.
"""
import argparse
from collections import Counter
import csv
from itertools import combinations
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from pcm import inspect, wav


# Include an AVX processor without AVX2. The two older models select SSE2.
# Also request a tier that the emulated processor cannot execute.
CPUS = (('Conroe', 'sse2', 'avx2'), ('SandyBridge', 'sse2', 'avx2'),
        ('Haswell-noTSX', 'avx2', 'avx512'))
MODES = {'native': (['-V2'], 44100), 'cbr': (['-b', '128'], 44100),
         'up': (['-V0', '--resample', '48'], 48000),
         'low': (['-b', '64', '--resample', '22.05'], 22050)}


def encode(build, cpu, source, target, flags, tier, *, reject=False):
    """Check the actual selection or require a diagnostic for an unavailable tier."""
    target.unlink(missing_ok=True)
    cmd = ['qemu-x86_64', '-cpu', cpu, '-E', f'LD_LIBRARY_PATH={build}/libmp3lame/.libs',
           build / 'frontend/.libs/lame', '--verbose', '--nohist']
    if reject:
        cmd.extend(['--vector', tier])
    result = subprocess.run([*cmd, *flags, source, target], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, timeout=30)
    if reject:
        error = f"this processor cannot run the '{tier}' vector routines"
        if result.returncode <= 0 or error not in result.stdout or target.exists():
            raise RuntimeError(f'Unexpected response to --vector {tier} on {cpu}: {result.stdout}')
        return None
    if result.returncode or f'vector routines: {tier.upper()}\n' not in result.stdout:
        raise RuntimeError(f'Expected {tier} on {cpu}: {result.stdout}')
    return target.read_bytes()


def compare(builds, work):
    """Compare complete output and check rejection of a higher tier on each model."""
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(('cpu_model', 'selected', 'rejected', 'signal', 'mode',
                     'audio_frames', 'mp3_bytes', 'all_three_identical'))
    source, out = work / 'input.wav', work / 'output.mp3'
    for signal, bits in [('switch', 24), ('impulses', 'f32')]:
        source.write_bytes(wav(signal, 44100, 13837, 2, bits))
        for cpu, tier, unsupported in CPUS:
            for build in builds:
                encode(build, cpu, source, out, ['-V2'], unsupported, reject=True)
            for mode, (flags, rate) in MODES.items():
                outputs = [encode(b, cpu, source, out, flags, tier) for b in builds]
                if outputs[0] != outputs[2] or outputs[1] != outputs[2]:
                    raise RuntimeError(f'{cpu} {signal} {mode} output differs')
                frames = inspect(outputs[2], Counter(), 2, rate)
                writer.writerow((cpu, tier, unsupported, signal, mode, frames, len(outputs[2]), 1))
            sys.stdout.flush()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('builds', nargs=3, type=Path, help='original previous candidate')
    args = parser.parse_args()
    paths = [p.resolve() for p in args.builds]
    libraries = [p / 'libmp3lame/.libs/libmp3lame.so.0' for p in paths]
    if any(a.samefile(b) for a, b in combinations(libraries, 2)):
        parser.error('Specify three distinct shared builds')
    with TemporaryDirectory() as temp:
        compare(paths, Path(temp))
