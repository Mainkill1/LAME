"""Compare high-quality VBR presets on local 44.1 kHz stereo recordings.

GstPEAQ scores only lossless inputs. All MP3s must decode to the original shape.
Run with a fresh directory from review/prepare.sh and a local FFmpeg installation.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import csv
import filecmp
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmark import TOP, decode, encoder, probe


PROFILES = {**TOP, 'repeat': ['-V0']}
BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
FIELDS = ('file_index', 'codec', 'samples', 'profile', 'mp3_bytes', 'kbps', 'frames',
          'spare_bytes', 'same_mp3_as_v0', 'same_pcm_as_v0', 'sdr_left_db', 'sdr_right_db',
          'odg_basic', 'odg_advanced')


def inspect_stream(path):
    """Count unused whole payload bytes, excluding the Xing frame and side information."""
    data = path.read_bytes()
    pos = capacity = used = count = end = 0
    while pos < len(data):
        header = data[pos:pos + 4]
        if (len(header) != 4 or header[:2] != b'\xff\xfb' or header[3] >> 6 == 3
                or header[2] & 12 or header[2] >> 4 in (0, 15)):
            raise ValueError(f'Expected 44.1 kHz stereo MPEG-1 Layer III at {pos} in {path}')
        size = 144000 * BITRATES[header[2] >> 4] // 44100 + ((header[2] >> 1) & 1)
        if not pos:
            if data[36:40] != b'Xing' or int.from_bytes(data[48:52], 'big') != len(data):
                raise ValueError(f'Expected a complete Xing tag in {path}')
        else:
            # Stereo side information begins with 20 bits (back pointer, private
            # bits and scfsi), then four 59-bit records starting with part2_3_length.
            side = int.from_bytes(data[pos + 4:pos + 36], 'big')
            back = side >> 247
            bits = sum((side >> (59 * i + 47)) & 4095 for i in range(4))
            needed = (bits + 7) // 8
            if capacity - back < end or back + size - 36 < needed:
                raise ValueError(f'Invalid payload boundary in frame {count + 1}')
            end = capacity - back + needed
            capacity += size - 36
            used += needed
            count += 1
        pos += size
    if not count or pos != len(data) or int.from_bytes(data[44:48], 'big') != count:
        raise ValueError(f'Incomplete file {path}')
    return count, capacity - used


def wav_shape(path):
    """Read the sample count of an uncompressed, seekable WAV at the original rate."""
    response = subprocess.check_output([
        'ffprobe', '-v', 'error', '-of', 'json', '-select_streams', 'a:0',
        '-show_entries', 'stream=sample_rate,time_base,channels,duration_ts', path])
    stream = json.loads(response)['streams'][0]
    if (stream['sample_rate'], stream['channels'], stream['time_base']) != ('44100', 2, '1/44100'):
        raise ValueError(f'Expected stereo 44.1 kHz PCM in {path}')
    samples = int(stream['duration_ts'])
    if samples <= 0:
        raise ValueError(f'Empty WAV in {path}')
    return samples


def to_float(source, dest, *, resample=False):
    """Decode once with gapless trimming. Resample only the scorer's input copies."""
    decoder = ['-c:a', 'mp3float'] if source.suffix == '.mp3' else []
    rate = ['-ar', '48000'] if resample else []
    subprocess.run(['ffmpeg', '-nostdin', '-n', '-v', 'error', '-xerror', '-threads', '1',
                    *decoder, '-i', source, '-map', '0:a:0', '-map_metadata', '-1',
                    *rate, '-c:a', 'pcm_f32le', '-fflags', '+bitexact', dest], check=True)


def sdr(ref, decoded):
    """Report per-channel waveform error with no gain or alignment adjustment."""
    proc = subprocess.run([
        'ffmpeg', '-nostdin', '-nostats', '-hide_banner', '-i', ref, '-i', decoded,
        '-filter_complex', '[0:a]aformat=sample_fmts=dblp[a];[1:a]aformat=sample_fmts=dblp[b];'
        '[a][b]asdr', '-f', 'null', '-'], check=True, stderr=subprocess.PIPE, text=True)
    values = re.findall(r'SDR ch\d+: (\S+) dB', proc.stderr)
    if len(values) != 2 or not all(math.isfinite(float(v)) for v in values):
        raise RuntimeError(f'Missing stereo SDR for {decoded}')
    return values


def grade(ref, decoded, mode):
    """Require a finite score and a successful exit from the scorer."""
    # A stalled GStreamer pipeline must not leave an incomplete score table.
    seconds = ref.stat().st_size / (48000 * 8)
    timeout = max(15, int(0.6 * seconds))
    for trial in range(3):
        try:
            output = subprocess.check_output(['peaq', '--' + mode, ref, decoded],
                                             text=True, timeout=timeout)
            break
        except subprocess.TimeoutExpired:
            if trial == 2:
                raise
            print(f'Retrying stalled {mode} score for {decoded.name}', file=sys.stderr, flush=True)
    result = re.search(r'Objective Difference Grade:\s*(\S+)', output)
    if not result or not math.isfinite(float(result[1])):
        raise RuntimeError(f'Unscored {mode} comparison for {decoded}')
    return result[1]


def check_track(job):
    """Encode the same source at each setting and calibrate against a repeated V0 run."""
    index, source, program, work, profiles = job
    binary, env = program
    folder = work / str(index)
    folder.mkdir()
    codec = probe(source)['codec_name']
    ref = folder / 'ref.wav'
    decode(source, ref, api=False)
    samples = wav_shape(ref)
    score_ref = folder / 'ref48.wav'
    if codec == 'flac':
        to_float(ref, score_ref, resample=True)
    results = []
    base, base_pcm = folder / 'V0.mp3', folder / 'V0.wav'
    for name in profiles:
        mp3, pcm = folder / f'{name}.mp3', folder / f'{name}.wav'
        subprocess.run([binary, '--quiet', *PROFILES[name], ref, mp3], env=env, check=True)
        frames, spare = inspect_stream(mp3)
        size = mp3.stat().st_size
        to_float(mp3, pcm)
        if wav_shape(pcm) != samples:
            raise ValueError(f'Decoded length changed for track {index} {name}')
        equal = [int(filecmp.cmp(x, y, shallow=False)) for x, y in [(mp3, base), (pcm, base_pcm)]]
        metrics = ['', '', '', '']
        if codec == 'flac':
            comparison = folder / 'decoded48.wav'
            to_float(pcm, comparison, resample=True)
            metrics = [*sdr(ref, pcm), *(grade(score_ref, comparison, mode)
                                        for mode in ('basic', 'advanced'))]
            comparison.unlink()
        if name == 'repeat' and (equal != [1, 1] or metrics != results[0][-4:]):
            raise RuntimeError(f'Unstable control for track {index}')
        results.append([index, codec, samples, name, size, f'{size * 352.8 / samples:.4f}',
                        frames, spare, *equal, *metrics])
        if name != 'V0':
            pcm.unlink()
        print(f'Track {index} {name} complete', file=sys.stderr, flush=True)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path, help='standard CLI build with shared library')
    parser.add_argument('media', type=Path, help='local FLAC and Ogg Vorbis directory')
    parser.add_argument('-j', '--jobs', type=int, default=2)
    parser.add_argument('--profiles', nargs='+', choices=PROFILES, default=list(PROFILES))
    parser.add_argument('--keep', type=Path, help='retain local test encodes in a new directory')
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('Choose a positive worker count')
    profiles = list(dict.fromkeys(['V0', 'repeat', *args.profiles]))
    files = sorted(p for p in args.media.resolve().iterdir()
                   if p.is_file() and p.suffix.lower() in ('.flac', '.ogg'))
    if not files:
        parser.error('No FLAC or Ogg files')
    program = encoder(args.build.resolve(), None)
    if args.keep:
        args.keep.mkdir(mode=0o700)
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(FIELDS)
    with nullcontext(args.keep) if args.keep else TemporaryDirectory() as work:
        jobs = [(i, src, program, Path(work), profiles) for i, src in enumerate(files, 1)]
        # The longest lossless references take most of the scoring time.
        jobs.sort(key=lambda j: (j[1].suffix.lower() == '.flac', j[1].stat().st_size), reverse=True)
        with ThreadPoolExecutor(args.jobs) as pool:
            futures = [pool.submit(check_track, job) for job in jobs]
            for future in as_completed(futures):
                writer.writerows(future.result())
                sys.stdout.flush()


if __name__ == '__main__':
    main()
