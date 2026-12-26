"""Compare compressed-input folder conversions against original WAV encodes.

Requires FFmpeg with FLAC and libvorbis encoders and FFprobe.
"""
import argparse
import csv
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from pcm import wav

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'misc'))
import lame_batch


RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 37801, 44100, 48000, 96000)
FORMATS = {'16.flac': ['flac', '-sample_fmt', 's16'],
           '24.flac': ['flac', '-sample_fmt', 's32'],
           'vorbis.ogg': ['libvorbis']}
SETTINGS = {'v0': ['-V0'], 'abr56': ['--abr', '56'],
            'low': ['-b', '64', '--resample', '22.05']}


def fixtures(folder):
    """Write mono and stereo noise files with and without a known sample count."""
    for rate in RATES:
        for channels in (1, 2):
            samples = wav('switch', rate, rate // 3 + 137, channels, 24)
            for fmt, codec in FORMATS.items():
                source = folder / f'{rate}-{channels}-{fmt}'
                subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', 'pipe:0', '-c:a',
                                *codec, source], input=samples, check=True)
                yield source, rate, channels, fmt, True
                if fmt == '24.flac' and rate == 44100:
                    # FLAC permits a zero total sample count on a streaming input.
                    extra = folder / f'unknown-{source.name}'
                    data = bytearray(source.read_bytes())
                    data[21] &= 0xf0
                    data[22:26] = bytes(4)
                    extra.write_bytes(data)
                    yield extra, rate, channels, fmt, False


def reference(original, source, pcm, output, settings):
    """Decode to a seekable WAV with independently selected precision."""
    info = lame_batch.probe(source)
    codec = 'pcm_f32le' if info['codec_name'] == 'vorbis' else {
        '16': 'pcm_s16le', '24': 'pcm_s24le'}[info['bits_per_raw_sample']]
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-threads', '1', '-i', source,
                    '-map', '0:a:0', '-map_metadata', '-1', '-c:a', codec, '-fflags', '+bitexact',
                    pcm], check=True)
    for mode, flags in settings.items():
        dest = output / f'{mode}-{source.stem}.mp3'
        subprocess.run([original, '--quiet', *flags, pcm, dest], check=True)
        if not dest.stat().st_size:
            raise RuntimeError(f'Empty reference for {dest}')
    pcm.unlink()
    return info


def compare(base, previous, work):
    """Test both folder tools including decoder choice and fallback inspection."""
    folder = work / 'input'
    folder.mkdir()
    files = list(fixtures(folder))
    for source, rate, channels, fmt, fast in files:
        truth = reference(base / 'original/frontend/lame', source, work / 'ref.wav', work, SETTINGS)
        direct = lame_batch.header_info(source)
        if (direct is not None) != fast:
            raise RuntimeError(f'Unexpected probe path for {source.name}')
        if int(truth['sample_rate']) != rate or truth['channels'] != channels:
            raise RuntimeError(f'Unexpected stream layout for {source.name}')
        cmd = lame_batch.inspect((source, work / 'dummy.mp3'))[-1]
        if cmd != lame_batch.decoder_command(source, truth):
            raise RuntimeError(f'Decoder command difference for {source.name}')
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(('rate', 'channels', 'format', 'header_read', 'setting',
                     'mp3_bytes', 'all_three_identical'))
    pairs = [(previous / 'original-source', previous / 'original'), (ROOT, base / 'candidate')]
    names = {src.stem + '.mp3' for src, *_ in files}
    for mode, flags in SETTINGS.items():
        for i, (tree, build) in enumerate(pairs):
            dest = work / f'{mode}-{i}'
            subprocess.run([sys.executable, '-B', tree / 'misc/lame_batch.py', '--encoder',
                            build / 'frontend/lame', '-j', '3', *flags, '-o', dest, folder],
                           check=True, stdout=subprocess.DEVNULL)
            if {p.name for p in dest.iterdir()} != names:
                raise RuntimeError(f'Changed file set in {dest}')
            for src, rate, channels, fmt, fast in files:
                ref = (work / f'{mode}-{src.stem}.mp3').read_bytes()
                if (dest / (src.stem + '.mp3')).read_bytes() != ref:
                    raise RuntimeError(f'Different output for {mode} {src.name} in {dest}')
                if i:
                    writer.writerow((rate, channels, fmt, int(fast), mode, len(ref), 1))
        sys.stdout.flush()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path, help='directory from prepare.sh')
    parser.add_argument('previous', type=Path, help='directory from prepare.sh --previous')
    args = parser.parse_args()
    with TemporaryDirectory() as scratch:
        compare(args.base.resolve(), args.previous.resolve(), Path(scratch))
