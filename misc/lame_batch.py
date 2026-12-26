#!/usr/bin/env python3
"""Convert independent tracks with a selected LAME executable.

    python3 misc/lame_batch.py --encoder ./frontend/lame -j 8 -V2 -o mp3 album

Uses the Python 3.9+ standard library. FLAC and Vorbis also need ffprobe and
ffmpeg on PATH. A destination must support hard links for atomic publication.
The converter never deletes inputs or replaces an existing MP3. Completed
tracks stay in place if a different track fails.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


EXTENSIONS = {".flac", ".ogg", ".wav"}
ERRORS = (OSError, ValueError, subprocess.CalledProcessError)
# Output sample rates in kHz and the corresponding MP3 frame bitrates in kbps.
# Keep these in sync with samplerate_table and bitrate_table in tables.c.
RATES = (
    ((32, 44.1, 48), (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)),
    ((16, 22.05, 24), (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)),
    ((8, 11.025, 12), (8, 16, 24, 32, 40, 48, 56, 64)),
)


def plan(inputs, output):
    """Check the entire output namespace before starting a conversion."""
    tracks = {}
    for path in inputs:
        if path.is_dir():
            files = sorted(f for f in path.iterdir()
                           if f.is_file() and f.suffix.lower() in EXTENSIONS)
        elif path.is_file() and path.suffix.lower() in EXTENSIONS:
            files = [path]
        else:
            raise ValueError(f"Expected a WAV, FLAC, Ogg Vorbis file or directory: {path}")
        if not files:
            raise ValueError(f"No supported files in {path}")
        for source in files:
            dest = output / (source.stem + ".mp3")
            key = dest.name.casefold()
            if key in tracks or os.path.lexists(dest):
                raise ValueError(f"Duplicate or existing destination: {dest}")
            tracks[key] = (source.absolute(), dest)
    return tracks.values()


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


def decoder_command(source, info):
    """Decode to a WAV pipe with the input rate, channels and sample precision."""
    if info["codec_name"] == "vorbis":
        fmt = "pcm_f32le"
    elif info["codec_name"] == "flac":
        fmt = {"16": "pcm_s16le", "24": "pcm_s24le"}.get(info.get("bits_per_raw_sample"))
        if not fmt:
            raise ValueError(f"Expected 16-bit or 24-bit FLAC in {source}")
    else:
        raise ValueError(f"Expected FLAC or Ogg Vorbis in {source}")
    return [
        "ffmpeg", "-nostdin", "-n", "-v", "error", "-xerror", "-threads", "1", "-i", source,
        "-map", "0:a:0", "-map_metadata", "-1", "-c:a", fmt, "-fflags", "+bitexact",
        "-f", "wav", "pipe:1",
    ]


def inspect(track):
    """Estimate duration for scheduling, without requiring FFmpeg for WAV."""
    source, dest = track
    if source.suffix.lower() == ".wav":
        return source.stat().st_size / 176400, source, dest, None
    info = probe(source)
    if info.get("channels") not in (1, 2):
        raise ValueError(f"Expected mono or stereo input: {source}")
    duration = info.get("duration", "N/A")
    return (0 if duration == "N/A" else float(duration)), source, dest, decoder_command(source, info)


def check_wave(path):
    """Catch incomplete RIFF files even when the encoder accepts a short read."""
    with path.open("rb") as reader:
        header = reader.read(12)
        length = os.fstat(reader.fileno()).st_size
    if header[:4] != b"RIFF" or header[8:] != b"WAVE":
        raise ValueError("Expected a RIFF WAV input")
    if int.from_bytes(header[4:8], "little") + 8 > length:
        raise ValueError("Truncated WAV input")


def convert(track, encoder, flags):
    """Only publish a complete, nonempty MP3. A concurrent writer wins safely."""
    _, source, dest, decoder = track
    with TemporaryDirectory(dir=dest.parent, prefix=".lame-") as tmp:
        mp3 = Path(tmp) / "track.mp3"
        command = [encoder, "--quiet", *flags]
        if decoder is None:
            check_wave(source)
            subprocess.run([*command, source, mp3], check=True, stdin=subprocess.DEVNULL)
        else:
            # Keep MP3 output seekable so LAME can finalize the VBR and gapless tags.
            with subprocess.Popen(decoder, stdout=subprocess.PIPE) as pipe:
                with pipe.stdout:
                    subprocess.run([*command, "-", mp3], stdin=pipe.stdout, check=True)
                # LAME can finalize a partial track when its input pipe closes.
                if pipe.wait():
                    raise subprocess.CalledProcessError(pipe.returncode, decoder)
        if not mp3.stat().st_size:
            raise ValueError("Encoder returned an empty file")
        os.link(mp3, dest)


def main():
    """Run bounded, independent encoder processes, one per track."""
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    parser = argparse.ArgumentParser(
        description="Convert WAV, FLAC and Ogg Vorbis to MP3. Existing outputs are never replaced.",
        epilog="FLAC and Vorbis require ffprobe and ffmpeg. Source metadata is not copied.",
    )
    parser.add_argument("--encoder", type=Path, required=True, help="path to this build's LAME CLI")
    parser.add_argument("-o", "--output-dir", type=Path, required=True)
    parser.add_argument("-j", "--jobs", type=int, default=min(8, cpus or 1),
                        help="parallel tracks (default: %(default)s)")
    rate = parser.add_mutually_exclusive_group()
    rate.add_argument("-V", type=float, metavar="QUALITY", help="VBR quality (default: 2)")
    rate.add_argument("-b", type=int, metavar="KBPS", help="constant bitrate")
    rate.add_argument("--abr", type=int, metavar="KBPS", help="average bitrate")
    parser.add_argument("--resample", type=float, metavar="RATE",
                        help="MP3 sample rate in kHz or Hz (e.g. 44.1 or 44100)")
    parser.add_argument("inputs", type=Path, nargs="+", help="files or directories (one level)")
    args = parser.parse_args()

    # Keep the path to a libtool wrapper intact, including any symlinks.
    encoder = args.encoder.absolute()
    if not encoder.is_file() or not os.access(encoder, os.X_OK):
        parser.error(f"Cannot execute {encoder}")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    khz = args.resample
    if khz is not None and khz >= 1000:
        khz /= 1000
    allowed = {br for rates, bitrates in RATES if khz is None or khz in rates
               for br in bitrates}
    if not allowed:
        parser.error("Unsupported MP3 sample rate")
    if args.b is not None:
        if args.b not in allowed:
            parser.error(f"Choose a supported bitrate in kbps from {sorted(allowed)}")
        flags = ["-b", str(args.b)]
    elif args.abr is not None:
        if not min(allowed) <= args.abr <= max(allowed):
            parser.error(f"Choose --abr between {min(allowed)} and {max(allowed)} kbps")
        flags = ["--abr", str(args.abr)]
    else:
        quality = 2 if args.V is None else args.V
        if not 0 <= quality < 10:
            parser.error("-V must be in [0, 10)")
        flags = ["-V", str(quality)]
    if khz is not None:
        flags += ["--resample", str(khz)]

    failed = 0
    try:
        tracks = plan(args.inputs, args.output_dir.absolute())
        with ThreadPoolExecutor(max_workers=min(args.jobs, len(tracks))) as pool:
            # Start longer tracks first to reduce idle time at the end.
            order = sorted(pool.map(inspect, tracks), key=lambda item: item[0], reverse=True)
            args.output_dir.mkdir(parents=True, exist_ok=True)
            pending = {pool.submit(convert, t, encoder, flags): t[1] for t in order}
            for future in as_completed(pending):
                try:
                    future.result()
                except ERRORS as exc:
                    print(f"{pending[future]}: {exc}", file=sys.stderr)
                    failed += 1
    except ERRORS as exc:
        parser.error(str(exc))
    print(f"Converted {len(tracks) - failed}/{len(tracks)} tracks to {args.output_dir}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
