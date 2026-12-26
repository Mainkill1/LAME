"""Test the experimental two-pass packer on 44.1 kHz stereo FLAC or Vorbis.

Keep only verified, non-growing outputs. This slow experiment is separate
from the normal CLI and from misc/lame_batch.py.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from benchmark import decode, encoder, run
from size_quality import inspect_stream, to_float, wav_shape


SETTINGS = ('V0', 'V0.125', 'V0.375', 'V1', 'V2')
FIELDS = ('profile', 'file_index', 'frames', 'base_bytes', 'new_bytes',
          'base_spare_bytes', 'new_spare_bytes', 'saved_bytes', 'saved_pct',
          'same_float', 'same_s16')


def same_bytes(a, b):
    """Compare reused temporary paths without caching metadata or results."""
    with a.open('rb') as left, b.open('rb') as right:
        while True:
            chunk = left.read(1024 * 1024)
            if chunk != right.read(1024 * 1024):
                return False
            if not chunk:
                return True


def crc_table():
    """Build the reflected CRC-16 table used by both LAME checksums."""
    table = []
    for crc in range(256):
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
        table.append(crc)
    return tuple(table)


CRC_TABLE = crc_table()


def checksum(data):
    """Compute the checksum independently from the encoder."""
    crc = 0
    for byte in data:
        crc = CRC_TABLE[(crc ^ byte) & 255] ^ (crc >> 8)
    return crc


def tag(path):
    """Keep the stream identity, frame count, ReplayGain, delay and padding."""
    # The packer accepts only 44.1 kHz with an unpadded 128 kbps Xing frame.
    stream = path.read_bytes()
    header = stream[:192]
    if (len(stream) <= 417 or header[2] & 0xfe != 0x90 or header[156:160] != b'LAME'
            or int.from_bytes(header[184:188], 'big') != len(stream)
            or int.from_bytes(header[190:192], 'big') != checksum(header[:190])
            or list(header[52:152]) != sorted(header[52:152])):
        raise ValueError('Invalid LAME tag or seek table')
    if int.from_bytes(header[188:190], 'big') != checksum(memoryview(stream)[417:]):
        raise ValueError('Invalid audio checksum')
    # Byte length, seek positions and checksums must describe the new stream.
    return header[:48], header[152:184]


def compare_decoders(reference, packed, decoder, frames, folder):
    """Require exact float32 and 16-bit output from two independent decoders."""
    binary, env = decoder
    a, b = folder / 'before.wav', folder / 'after.wav'
    for method in ('mp3float', 'mpg123'):
        for source, dest in ((reference, a), (packed, b)):
            if method == 'mp3float':
                to_float(source, dest)
                if wav_shape(dest) != frames:
                    raise ValueError('Unexpected float32 output length')
            else:
                subprocess.run([binary, '--quiet', '--decode', source, dest], env=env, check=True)
                with wave.open(str(dest), 'rb') as output:
                    if output.getparams()[:4] != (2, 2, 44100, frames):
                        raise ValueError('Unexpected 16-bit output format or length')
        if not same_bytes(a, b):
            raise ValueError(f'{method} returned different PCM')
        a.unlink()
        b.unlink()


def check(job):
    """Work in a private directory. Publish each output after all checks pass."""
    index, source, args = job
    results = []
    with TemporaryDirectory(dir=args.keep) as temporary:
        work = Path(temporary)
        wav = work / 'input.wav'
        decode(source, wav, api=False)
        samples = wav_shape(wav)
        for name in args.profiles:
            ref, packed = work / 'original.mp3', work / 'compact.mp3'
            subprocess.run([args.packer, '-' + name, wav, ref, packed], check=True)
            if args.reference:
                original = work / 'direct.mp3'
                run(args.reference, wav, original, name, api=False)
                if not same_bytes(ref, original):
                    raise ValueError(f'Different reference MP3 on track {index}, {name}')
            f1, spare1 = inspect_stream(ref)
            f2, spare2 = inspect_stream(packed)
            old, new = ref.stat().st_size, packed.stat().st_size
            if f1 != f2 or tag(ref) != tag(packed) or new > old:
                raise ValueError(f'Unexpected frame count, tag or size on track {index}, {name}')
            compare_decoders(ref, packed, args.decoder, samples, work)
            results.append((name, index, f1, old, new, spare1, spare2, old - new,
                            round(100 * (1 - new / old), 5), 1, 1))
            if args.keep:
                dest = args.keep / name / (source.stem + '.mp3')
                os.link(packed if new < old else ref, dest)
            ref.unlink()
            packed.unlink()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packer', type=Path, help='experimental executable built with compact.c')
    parser.add_argument('decoder', type=Path, help='shared LAME build with mpg123 decoding')
    parser.add_argument('media', type=Path, help='folder with FLAC and Ogg Vorbis files')
    parser.add_argument('--reference', type=Path, help='also compare with this ordinary CLI build')
    parser.add_argument('--profiles', nargs='+', choices=SETTINGS, default=['V0'])
    parser.add_argument('-j', '--jobs', type=int, default=1)
    parser.add_argument('--keep', type=Path, help='publish verified MP3s in a new directory')
    args = parser.parse_args()
    if args.jobs < 1 or not args.packer.is_file() or not os.access(args.packer, os.X_OK):
        parser.error('Provide an executable packer and a positive job count')
    args.packer = args.packer.resolve()
    args.decoder = encoder(args.decoder.resolve(), None)
    if args.reference:
        args.reference = encoder(args.reference.resolve(), None)
    args.profiles = list(dict.fromkeys(args.profiles))
    paths = sorted(p for p in args.media.resolve().iterdir()
                   if p.is_file() and p.suffix.lower() in ('.flac', '.ogg'))
    if not paths or len({p.stem.casefold() for p in paths}) != len(paths):
        parser.error('Choose at least one supported file with distinct output names')
    if args.keep:
        args.keep = args.keep.absolute()
        if os.path.lexists(args.keep):
            parser.error('Choose a new output directory, existing paths are never replaced')
        args.keep.mkdir(mode=0o700)
        for name in args.profiles:
            (args.keep / name).mkdir()
    output = csv.writer(sys.stdout, lineterminator='\n')
    output.writerow(FIELDS)
    with ThreadPoolExecutor(args.jobs) as pool:
        jobs = [(i, source, args) for i, source in enumerate(paths, 1)]
        for rows in pool.map(check, jobs):
            output.writerows(rows)
            sys.stdout.flush()


if __name__ == '__main__':
    main()
