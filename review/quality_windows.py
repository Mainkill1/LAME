"""Score consecutive excerpts of the lossless inputs kept by size_quality.py."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory

from size_quality import PROFILES, grade, to_float


RATE = 48000
BYTES_PER_FRAME = 8


def payload(file):
    """Locate stereo float32 data and check the WAV format before extracting frames."""
    header = file.read(12)
    if header[:4] != b'RIFF' or header[8:] != b'WAVE':
        raise ValueError('Expected RIFF/WAVE input')
    valid = False
    while True:
        chunk, size = struct.unpack('<4sI', file.read(8))
        if chunk == b'data':
            if not valid or size % BYTES_PER_FRAME:
                raise ValueError('Expected complete stereo 48 kHz float32 PCM frames')
            return size // BYTES_PER_FRAME
        if chunk == b'fmt ':
            fmt = file.read(size)
            code, channels, rate, _, width, bits = struct.unpack_from('<HHIIHH', fmt)
            if code == 65534 and len(fmt) >= 40:
                code = struct.unpack_from('<I', fmt, 24)[0]
            valid = (code, channels, rate, width, bits) == (3, 2, RATE, BYTES_PER_FRAME, 32)
        else:
            file.seek(size, 1)
        if size % 2:
            file.seek(1, 1)


def extract(file, count, path):
    """Write a sample-exact slice as a new float WAV."""
    n = count * BYTES_PER_FRAME
    data = file.read(n)
    if len(data) != n:
        raise ValueError('Short input while reading a comparison window')
    with path.open('wb') as out:
        out.write(struct.pack('<4sI8sIHHIIHHH', b'RIFF', n + 50, b'WAVEfmt ', 18,
                              3, 2, RATE, RATE * BYTES_PER_FRAME, BYTES_PER_FRAME, 32, 0))
        out.write(struct.pack('<4sII4sI', b'fact', 4, count, b'data', n))
        out.write(data)


def windows(samples, seconds):
    """Use the full signal once, merging the final short tail into its predecessor."""
    width = seconds * RATE
    while samples >= 2 * width:
        yield width
        samples -= width
    if samples:
        yield samples


def check(job):
    """Resample the whole track once so chunk boundaries do not reset the resampler."""
    folder, name, seconds = job
    rows = []
    with TemporaryDirectory() as scratch:
        work = Path(scratch)
        full = work / 'decoded48.wav'
        pcm = work / 'native.wav'
        to_float(folder / (name + '.mp3'), pcm)
        to_float(pcm, full, resample=True)
        pcm.unlink()
        ref_clip, test_clip = work / 'a.wav', work / 'b.wav'
        with (folder / 'ref48.wav').open('rb') as src, full.open('rb') as dst:
            frames = payload(src)
            if payload(dst) != frames or frames <= 0:
                raise ValueError(f'Different lengths on track {folder.name} {name}')
            start = 0
            for count in windows(frames, seconds):
                extract(src, count, ref_clip)
                extract(dst, count, test_clip)
                result = []
                for mode in ('basic', 'advanced'):
                    try:
                        result.append(grade(ref_clip, test_clip, mode))
                    except RuntimeError as exc:
                        # Keep the window visible. Report empty scores separately.
                        print(f'Track {folder.name} {name} at {start / RATE}s: {exc}',
                              file=sys.stderr, flush=True)
                        result.append('')
                rows.append((folder.name, name, start, count, *result))
                start += count
    return rows


def scored_profiles(names):
    """Always include V0 once. Its repeat and -q0 are full-track controls."""
    return [p for p in dict.fromkeys(['V0', *names]) if p not in ('q0', 'repeat')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tracks', type=Path, help='the --keep directory from size_quality.py')
    parser.add_argument('--profiles', nargs='+', choices=PROFILES, default=list(PROFILES))
    parser.add_argument('--seconds', type=int, default=12)
    parser.add_argument('-j', '--jobs', type=int, default=2)
    args = parser.parse_args()
    if args.jobs < 1 or args.seconds < 1:
        parser.error('Choose a positive window size and worker count')
    folders = sorted((p.parent for p in args.tracks.glob('*/ref48.wav')),
                     key=lambda p: (p / 'ref48.wav').stat().st_size, reverse=True)
    if not folders:
        parser.error('No lossless references found')
    profiles = scored_profiles(args.profiles)
    jobs = [(f, profile, args.seconds) for profile in profiles for f in folders]
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(('file_index', 'profile', 'start_48k', 'samples_48k', 'odg_basic', 'odg_advanced'))
    with ThreadPoolExecutor(args.jobs) as pool:
        futures = [pool.submit(check, job) for job in jobs]
        for future in as_completed(futures):
            writer.writerows(future.result())
            sys.stdout.flush()


if __name__ == '__main__':
    main()
