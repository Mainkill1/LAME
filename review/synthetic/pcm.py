"""Compare finalized LAME files for deterministic noise, transients and PCM limits."""
import argparse
from collections import Counter
import hashlib
from pathlib import Path
import random
import struct
import subprocess
import tempfile


def cases():
    # Signal, sample rate, sample count, channels, sample format.
    for size in (1, 191, 192, 193, 575, 576, 577, 1151, 1152, 1153, 2303, 2304, 2305):
        yield "ends", 44100, size, 2, 16
    for bits in (8, 16, 24, 32, "f32"):
        yield "floor", 48000, 12673, 1, bits
        yield "limits", 44100, 16129, 2, bits
        yield "bursts", 32000, 35711, 2, bits
        yield "steps", 48000, 36865, 2, bits
    yield "silence", 44100, 49537, 2, 16
    for signal in ("equal", "opposite", "almost", "skew", "one", "switch", "impulses"):
        yield signal, 44100, 57601, 2, 24
    for i, rate in enumerate((8000, 11025, 12000, 16000, 22050, 24000, 37800, 64000, 88200, 96000)):
        yield ("impulses", "switch", "bursts")[i % 3], rate, rate // 2 + 13, 1 + i % 2, 32


def wav(signal, rate, size, channels, bits):
    """Return a complete WAVE file with signed PCM, unsigned bytes or IEEE floats."""
    floating = bits == "f32"
    width = 32 if floating else bits
    span = 1 << (width - 1)
    hi, lo = span - 1, -span
    near = span - (128 if floating else 2)
    # Values divided by span become the smallest subnormal and smallest normal floats.
    tiny = (0, -0.0, 2.0**-118, -(2.0**-95), 1, -1, 0, 3)
    rng = random.Random(0x6D125)
    data = bytearray()
    last = 0
    for i in range(size):
        x, y = rng.getrandbits(width) - span, rng.getrandbits(width) - span
        phase = i % 4608
        if signal == "ends":
            x, y = hi if i == 0 else 0, lo if i == size - 1 else 0
        elif signal == "floor":
            x = tiny[i % 8] if floating else x % 5 - 2
        elif signal == "limits":
            x = (lo, hi, -near, near, -1, 0, 1)[i % 7]
            y = (lo, hi, 0)[(i // 577) % 3]
        elif signal == "bursts":
            if phase >= (1, 31, 191, 192, 193, 575, 576, 577)[(i // 4608) % 8]:
                x, y = 0, 0
        elif signal == "steps":
            shift = (i // 576) % width
            x, y = x >> shift, y >> (width - 1 - shift)
        elif signal == "silence":
            x, y = 0, 0
        elif signal == "impulses":
            x = hi if phase in (191, 1152, 3457) else 0
            y = lo if phase in (192, 1151, 3456) else 0
        elif signal == "equal":
            y = x
        elif signal == "opposite":
            y = min(-x, hi)
        elif signal == "almost":
            y = x ^ 1
        elif signal == "skew":
            y, last = last, x
        elif signal == "one":
            y = 0
        elif signal == "switch":
            y = (x, min(-x, hi), y, 0)[phase // 1152]
        else:
            raise ValueError(signal)
        for s in (x, y)[:channels]:
            if floating:
                data += struct.pack("<f", s / span)
            elif width == 8:
                data.append(s + 128)
            else:
                data += s.to_bytes(width // 8, "little", signed=True)
    align = channels * width // 8
    fmt = struct.pack("<HHIIHH", 3 if floating else 1, channels, rate, rate * align, align, width)
    if floating:
        fmt += b'\0\0'
    body = b'WAVEfmt ' + struct.pack("<I", len(fmt)) + fmt
    if floating:
        body += b'fact' + struct.pack("<II", 4, size)
    body += b'data' + struct.pack("<I", len(data)) + data + b'\0' * (len(data) % 2)
    return b'RIFF' + struct.pack("<I", len(body)) + body


MPEG1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
MPEG2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)


def inspect(mp3, counts, channel_count, target):
    """Check tag and frame lengths, count audio blocks by type from Layer III side info."""
    pos = frames = 0
    while pos < len(mp3):
        sync, version, code, mode = mp3[pos:pos + 4]
        if sync != 255 or version not in (0xfb, 0xf3, 0xe3) or code >> 4 in (0, 15):
            raise ValueError(f"invalid frame at {pos}")
        high = version == 0xfb
        channels = 1 if mode >> 6 == 3 else 2
        side = (17 if channels == 1 else 32) if high else (9 if channels == 1 else 17)
        hz = (44100, 48000, 32000)[(code >> 2) & 3] // {0xfb: 1, 0xf3: 2, 0xe3: 4}[version]
        if channels != channel_count or (target and hz != target):
            raise ValueError(f"unexpected {channels} channels or {hz} Hz at {pos}")
        if pos == 0:
            tag, flags, expected, length = struct.unpack_from(">4sIII", mp3, 4 + side)
            if tag not in (b'Xing', b'Info') or flags & 3 != 3 or length != len(mp3):
                raise ValueError("missing or incomplete Xing/Info tag")
        else:
            frames += 1
            bits = int.from_bytes(mp3[pos + 4:pos + 4 + side], "big")
            # Side info ends with fixed-width granule/channel records.
            for j in range(channels * (2 if high else 1)):
                field = (bits >> ((59 if high else 63) * j + (23 if high else 22))) & 7
                counts[field & 3 if field & 4 else 0] += 1
        rates = MPEG1 if high else MPEG2
        pos += (144000 if high else 72000) * rates[code >> 4] // hz + ((code >> 1) & 1)
    if not frames or pos != len(mp3) or expected != frames:
        raise ValueError("empty or incomplete stream")
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('builds', nargs=3, type=Path, help='original, previous, candidate')
    parser.add_argument('--case', help='rerun one signal ID')
    args = parser.parse_args()
    builds = [b.resolve() for b in args.builds]
    if len(set(builds)) != 3:
        parser.error("need three different build directories")
    for build in builds:
        lib = (build / "libmp3lame/.libs/libmp3lame.so.0").resolve(strict=True)
        print(build, hashlib.sha256(lib.read_bytes()).hexdigest())
    digest, inputs, blocks = hashlib.sha256(), set(), Counter()
    total = n = frames = 0
    with tempfile.TemporaryDirectory() as tmp:
        for case in cases():
            name = '-'.join(map(str, case))
            if args.case and name != args.case:
                continue
            pcm = wav(*case)
            inputs.add(hashlib.sha256(pcm).digest())
            source = Path(tmp) / (name + '.wav')
            source.write_bytes(pcm)
            rate = case[1]
            target = {32000: 24000, 96000: 48000, 44100: 48000, 64000: 16000}.get(rate, 44100)
            modes = (('-b 64' if rate < 16000 else '-b 128', None),
                     ('-V 2', None),
                     ('--abr 56' if rate < 16000 else '--abr 112', None),
                     (f'-V 4 --resample {target / 1000:g}', target))
            for options, expected_hz in modes:
                out = []
                for i, build in enumerate(builds):
                    dest = Path(tmp) / f'{i}.mp3'
                    cmd = [build / 'frontend/.libs/lame', '--silent', *options.split(), source, dest]
                    env = dict(LC_ALL='C', LD_LIBRARY_PATH=str(build / 'libmp3lame/.libs'))
                    subprocess.run(cmd, check=True, cwd=tmp, env=env, timeout=30)
                    out.append(dest.read_bytes())
                    dest.unlink()
                for build, data in zip(builds, out[:2]):
                    if data != out[2]:
                        k = next((k for k, (a, b) in enumerate(zip(data, out[2])) if a != b),
                                 min(len(data), len(out[2])))
                        raise SystemExit(f"{name} {options} vs {build} byte {k} sizes {len(data)}/{len(out[2])}")
                try:
                    frames += inspect(out[2], blocks, case[3], expected_hz)
                except Exception as exc:
                    raise ValueError(f"{name} {options}") from exc
                total += len(out[2])
                digest.update(out[2])
                n += 1
            source.unlink()
    if not n or n != len(inputs) * 4 or (not args.case and len(blocks) != 4):
        raise SystemExit(f"insufficient coverage ({n}, {len(inputs)}, {blocks})")
    print(f"{len(inputs)} distinct WAVs, {n} cases, {3*n} encodes, {2*n} byte comparisons passed")
    print(f"Per build {frames} audio frames, {total} bytes, SHA256 {digest.hexdigest()}")
    print("Normal/start/short/stop granule-channel counts", *(blocks[i] for i in range(4)))


if __name__ == '__main__':
    main()
