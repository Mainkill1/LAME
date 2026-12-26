"""Make a private, offline ABX listening test from two whole-track LAME encodes."""
import argparse
from array import array
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmark import TOP, decode, encoder
from size_quality import inspect_stream, to_float, wav_shape


RATE = 44100


def extract(path, first, frames):
    """Take the same sample interval from a decoded stereo track, including both channels."""
    data = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-i', path, '-map', '0:a:0',
        '-af', f'atrim=start_sample={first}:end_sample={first + frames}',
        '-c:a', 'pcm_f32le', '-f', 'f32le', '-'])
    if len(data) != frames * 8:
        raise ValueError('Incomplete excerpt')
    samples = array('f', data)
    if sys.byteorder != 'little':
        samples.byteswap()
    return samples


def match_level(clips):
    """Match stereo RMS using one gain per excerpt, with common playback headroom."""
    rms = [math.sqrt(math.fsum(x * x for x in clip) / len(clip)) for clip in clips]
    if not all(math.isfinite(x) and x > 0 for x in rms):
        raise ValueError('Choose a nonsilent passage')
    headroom = min(1, 0.92 / max(max(map(abs, clip)) for clip in clips))
    encoded = []
    for clip, level in zip(clips, rms):
        gain = headroom * min(rms) / level
        matched = array('f', (sample * gain for sample in clip))
        if sys.byteorder != 'little':
            matched.byteswap()
        encoded.append(base64.b64encode(matched.tobytes()).decode('ascii'))
    if encoded[0] == encoded[1]:
        raise ValueError('The two clips have exactly the same playback samples')
    return encoded


def build_test(args, source, work):
    """Encode complete tracks before clipping to preserve encoder and filter history."""
    binary, env = encoder(args.build.resolve(), None)
    reference = work / 'reference.wav'
    decode(source, reference, api=False)
    samples = wav_shape(reference)
    first, frames = round(args.start * RATE), round(args.seconds * RATE)
    if first + frames > samples:
        raise ValueError(f'Choose an excerpt within {samples / RATE:.2f} seconds')
    flags = TOP[args.profile] if args.profile else [f'-V{args.quality:g}']
    labels = ['Source' if args.source else '-V0', ' '.join(flags)]
    clips = []
    for i, label in enumerate(labels):
        if label == 'Source':
            pcm = reference
        else:
            mp3, pcm = work / f'{i}.mp3', work / f'{i}.wav'
            subprocess.run([binary, '--quiet', *label.split(), reference, mp3], env=env, check=True)
            inspect_stream(mp3)
            to_float(mp3, pcm)
            if wav_shape(pcm) != samples:
                raise ValueError('MP3 delay or padding changed the decoded length')
        clips.append(extract(pcm, first, frames))
    spec = dict(track=args.index, start=first / RATE, rate=RATE, labels=labels,
                clips=match_level(clips))
    template = Path(__file__).with_name('listen.html').read_text(encoding='utf-8')
    marker = '<script id="clips" type="application/json">{}</script>'
    if template.count(marker) != 1:
        raise RuntimeError('Missing listening test template')
    # Only numeric data, fixed labels and base64 enter the document.
    return template.replace(marker, marker.replace('{}', json.dumps(spec, separators=(',', ':'))))


def write_private(path, html):
    """Create a new listening page with owner-only permissions on POSIX."""
    with open(path, 'x', encoding='utf-8',
              opener=lambda name, flags: os.open(name, flags, 0o600)) as dest:
        dest.write(html)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path, help='standard CLI build directory')
    parser.add_argument('media', type=Path, help='same directory as size_quality.py')
    parser.add_argument('index', type=int, help='one-based file index in sorted path order')
    setting = parser.add_mutually_exclusive_group()
    setting.add_argument('-V', dest='quality', type=float, default=0.375)
    setting.add_argument('--profile', choices=TOP, help='named profile in the quality report')
    parser.add_argument('--source', action='store_true', help='compare against the FLAC source')
    parser.add_argument('--start', type=float, default=0, help='offset in seconds')
    parser.add_argument('--seconds', type=float, default=12, help='excerpt length, 2 to 30 seconds')
    parser.add_argument('-o', '--output', type=Path, required=True, help='new local HTML file')
    args = parser.parse_args()
    if not 0 <= args.quality <= 2 or (not args.source and
                                     (not args.quality or args.profile in ('V0', 'q0'))):
        parser.error('Use a quality between 0 and 2 and choose different references')
    if not 2 <= args.seconds <= 30 or not math.isfinite(args.start) or args.start < 0:
        parser.error('Use a nonnegative start and 2 to 30 seconds of audio')
    files = sorted(p for p in args.media.resolve().iterdir()
                   if p.is_file() and p.suffix.lower() in ('.flac', '.ogg'))
    if not 1 <= args.index <= len(files):
        parser.error(f'Choose track 1 through {len(files)}')
    source = files[args.index - 1]
    if args.source and source.suffix.lower() != '.flac':
        parser.error('Use a lossless reference for --source')
    if args.output.exists():
        parser.error('Choose a new HTML file')
    with TemporaryDirectory() as scratch:
        html = build_test(args, source, Path(scratch))
    write_private(args.output, html)
    print(f'Wrote {args.output}. This private file includes audio. Keep it local.')


if __name__ == '__main__':
    main()
