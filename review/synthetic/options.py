"""Compare three Linux LAME builds using only synthesized noise and transients.

Use python3 -B options.py ORIGINAL PREVIOUS CANDIDATE with three shared builds.
By default every case runs with each x86 tier. Use --tiers to select a subset.
"""
import argparse
from collections import Counter
from hashlib import sha256
import os
from pathlib import Path
import random
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
import wave


TIERS = ('none', 'sse2', 'avx2', 'avx512')
RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
# The odd input rate exercises the limit on precomputed resampling windows.
SOURCES = (44100, 48000, 37801)
CHANNEL_MODE = {'s': 0, 'j': 1, 'f': 1, 'd': 2, 'm': 3, 'l': 3, 'r': 3}


def noise(path, rate):
    """Make nonperiodic stereo noise with changes of level, correlation and impulsive peaks."""
    rng = random.Random(0x13579 + rate)
    data = bytearray()
    for i in range(rate // 2 + 37):
        n, m = rng.randrange(-16000, 16000), rng.randrange(-16000, 16000)
        left, right = ((n, m), (n, n), (n, -n + (m >> 9)), (n >> 9, m >> 10),
                       (0, 0), (n, m >> 5), (n >> 5, m))[(i // 701) % 7]
        if i % 1729 in (0, 1, 575, 1151, 1152):
            left, right = rng.choice((-32768, 32767)), rng.randrange(-30000, 30000)
        data.extend(struct.pack('<hh', left, right))
    with wave.open(str(path), 'wb') as out:
        out.setparams((2, 2, rate, 0, 'NONE', 'not compressed'))
        out.writeframes(data)


def cases():
    """Vary seven channel modes, nine output rates and four bitrate algorithms together."""
    transforms = ('--scale 0.6875', '--swap-channel --scale 0.97', '--gain -8.75',
                  '--scale-l 1.125 --scale-r 0.28125', '--gain 2.75', '--scale 0.004')
    for r, rate in enumerate(RATES):
        cbr = (16, 40, 56, 48, 96, 144, 80, 192, 256)[r]
        abr = (21, 37, 59, 57, 87, 131, 115, 149, 213)[r]
        v = (9.875, 8.75, 7.25, 6.5, 5.125, 4.25, 2.875, 1.625, 0.25)[r]
        modes = (f'--cbr -b {cbr}', f'--abr {abr}', f'--vbr-old -V{v}', f'--vbr-new -V{v}')
        for b, mode in enumerate(modes):
            for c, channel in enumerate('jsfdmlr'):
                k = 3 * r + 5 * b + c
                options = f'{mode} --resample {rate} -q{k % 10} -m {channel}'
                # Left and right extraction set their own scale factors.
                options += ' ' + transforms[k % (3 if channel in 'lr' else len(transforms))]
                if k % 2:
                    options += ' -p'
                if k % 4 >= 2:
                    options += ' --nores'
                yield 'channels', SOURCES[(r + b + c) % 3], options
    for q in range(10):
        modes = ('--cbr -b 224', '--abr 139 -b 96 -B 224 -F',
                 f'--vbr-old -V{q}.375 -b 64 -B 256 -F',
                 f'--vbr-new -V{q}.625 -b 80 -B 224 -F')
        for b, mode in enumerate(modes):
            for i, policy in enumerate(('strict', 'maximum', 'default')):
                options = f'{mode} -q{q} --resample 44100 --buffer-constraint {policy}'
                options += (' --highpass 1.75 --highpass-width 0.45'
                            ' --lowpass 15.25 --lowpass-width 1.5',
                            ' --lowpass -1 --scale-r 0.5 -p --noreplaygain',
                            ' --swap-channel --gain -3.5 -t --nores')[(q + i + b) % 3]
                yield 'buffer', SOURCES[i], options
    for options in (
        '--freeformat -b 333 -q0 -p --nores',
        '--freeformat -b 123 -q2 -m d --resample 32',
        '--comp 10.25 -q1 --strictly-enforce-ISO -p',
        '--comp 17.5 -q4 -m m --resample 22.05',
        '--preset insane --swap-channel --scale-l 0.875 -p',
        '--preset extreme --gain -11 --buffer-constraint strict',
        '--preset standard --scale-r 0.025 --lowpass 16.75',
        '--preset medium -m f -p --nores',
        '--preset 147 --scale 0.9999 --replaygain-fast',
        '--abr 128500 -q2 -p --id3v2-only --tt noise --pad-id3v2-size 237',
        '--vbr-new -V0.01 -Y --athaa-sensitivity 3.875 -q0 --highpass 2',
        '--vbr-old -V0.99 -Y --athaa-sensitivity -1.25 -q1 --lowpass 17',
        '--vbr-new -V9.999 --scale 0.88 --swap-channel -m r',
        '--vbr-old -V2.41 -T --replaygain-id3v2 --add-id3v2 --tt transients',
        '--cbr -b 320 -q0 -m f --id3v1-only --tt noise -e 5 -o -c -p',
        '--cbr -b 8 -m m -q0 --resample 8 --nores -p',
    ):
        yield 'special', 44100, options


def encoder(build):
    """Confirm Linux loads this tree's shared library for this executable."""
    binary = build / 'frontend/.libs/lame'
    lib = build / 'libmp3lame/.libs/libmp3lame.so.0'
    paths = [str(lib.parent)]
    if os.environ.get('LD_LIBRARY_PATH'):
        paths.append(os.environ['LD_LIBRARY_PATH'])
    env = dict(LC_ALL='C', LD_LIBRARY_PATH=os.pathsep.join(paths))
    loaded = subprocess.check_output([binary], env=dict(env, LD_TRACE_LOADED_OBJECTS='1'))
    if os.fsencode(lib) not in loaded:
        raise RuntimeError(f'{binary} does not load {lib}')
    return binary, lib.resolve(), env


def check_header(data, args):
    """Check the first MP3 frame's layer, protection, channel mode and sample rate."""
    offset = 0
    if data.startswith(b'ID3'):
        # ID3v2 stores its payload length as four seven-bit digits.
        offset = 10 + sum(n << s for n, s in zip(data[6:10], (21, 14, 7, 0)))
    header = data[offset:offset + 4]
    if len(data) <= offset + 128 or header[0] != 255 or header[1] & 0xe6 != 0xe2:
        raise RuntimeError(f'Missing Layer III output from {args[0]}')
    protected = (header[1] & 1) == 0
    if protected != ('-p' in args):
        raise RuntimeError(f'{args[0]} wrote unexpected CRC flag')
    if '-m' in args:
        channel = args[args.index('-m') + 1]
        if header[3] >> 6 != CHANNEL_MODE[channel]:
            raise RuntimeError(f'{args[0]} wrote unexpected channel mode')
    if '--resample' in args:
        rate = float(args[args.index('--resample') + 1])
        bits = (header[1] >> 3) & 3
        divisor = {0: 4, 2: 2, 3: 1}[bits]
        actual = (44100, 48000, 32000)[(header[2] >> 2) & 3] // divisor
        if actual != round(rate * 1000 if rate < 1000 else rate):
            raise RuntimeError(f'{args[0]} wrote unexpected rate {actual}')


def encode(program, tier, options, source, out):
    """Require fresh nonempty Layer III output, successful exit and the requested vector tier."""
    binary, _, env = program
    out.unlink(missing_ok=True)
    args = [binary, '--verbose', '--nohist', '--vector', tier, *options.split(), source, out]
    p = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
    log = p.stdout.decode(errors='replace')
    if (p.returncode or f'vector routines: {tier.upper()}\n' not in log
            or re.search(r'^(warning:.*(ignor|obsolete|deprecated)|error:)', log, re.I | re.M)):
        raise RuntimeError(f'{binary} returned {p.returncode}\n{log}')
    data = out.read_bytes()
    check_header(data, args)
    return data


def identities(encoders):
    """Track loaded files ignoring access times."""
    stats = [p.stat() for binary, lib, _ in encoders for p in (binary, lib)]
    return [(s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns) for s in stats]


def main():
    """Compare the candidate against both baselines byte by byte, including all tags."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path, nargs=3, help='original previous candidate')
    parser.add_argument('--case', type=int, help='rerun one numbered case')
    parser.add_argument('--tiers', nargs='+', choices=TIERS, default=TIERS)
    args = parser.parse_args()
    if len(set(args.tiers)) != len(args.tiers):
        parser.error('Each vector tier may be specified once')
    encoders = [encoder(x.resolve()) for x in args.build]
    stats = identities(encoders)
    if len({s[:2] for s in stats[1::2]}) != 3:
        parser.error('Use three distinct libraries')
    counts = Counter()
    digest = sha256()
    total = 0
    print('Builds', *(x.resolve() for x in args.build), flush=True)
    with TemporaryDirectory() as tmp:
        sources = {r: Path(tmp) / f'noise{r}.wav' for r in SOURCES}
        for rate, path in sources.items():
            noise(path, rate)
        for number, (group, rate, flags) in enumerate(cases(), 1):
            if args.case is not None and number != args.case:
                continue
            for tier in args.tiers:
                try:
                    results = [encode(p, tier, flags, sources[rate], Path(tmp) / 'out.mp3')
                               for p in encoders]
                    for old, baseline in zip(results[:2], args.build[:2]):
                        if old != results[2]:
                            first = next((i for i, (a, b) in enumerate(zip(old, results[2]))
                                          if a != b), min(len(old), len(results[2])))
                            raise RuntimeError(f'Mismatch vs {baseline} at byte {first}, '
                                               f'sizes {len(old)} and {len(results[2])}')
                except Exception as err:
                    raise SystemExit(f'Case {number}, {rate} Hz --vector {tier} {flags}\n{err}')
                counts[group] += 1
                total += len(results[2])
                digest.update(results[2])
    if not counts:
        parser.error('No cases matched')
    if stats != identities(encoders):
        raise SystemExit('Encoder builds changed during this run')
    print('Verified vector selections', *args.tiers)
    print('Cases per group including vector choices', dict(counts))
    print(f'{sum(counts.values())} MP3s identical to both baselines, '
          f'{3 * sum(counts.values())} encodes, {total} bytes per build')
    print('Output SHA256 in case order', digest.hexdigest())


if __name__ == '__main__':
    main()
