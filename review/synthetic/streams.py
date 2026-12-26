#!/usr/bin/env python3
"""Compare libmp3lame through its public API on Linux x86-64.

Usage: python3 -B streams.py ORIGINAL PREVIOUS CANDIDATE [--case NUMBER]
Each build directory must contain libmp3lame/.libs/libmp3lame.so.0.
The full test requires SSE2, AVX2 and AVX-512. PCM and MP3 stay in memory.
"""
import argparse
import ctypes as C
import functools
import hashlib
import itertools
import marshal
from pathlib import Path
import subprocess
import sys

P, I, F, Z, S = C.c_void_p, C.c_int, C.c_float, C.c_size_t, C.c_char_p
APIS = {
    '': C.c_short, '_int': I, '_long': C.c_long, '_long2': C.c_long,
    '_float': F, '_ieee_float': F, '_ieee_double': C.c_double,
    '_interleaved': C.c_short, '_interleaved_int': I,
    '_interleaved_ieee_float': F, '_interleaved_ieee_double': C.c_double,
}
RATES = [
    (44100, 44100), (8000, 8000), (48000, 48000), (96000, 48000), (192000, 32000),
    (44100, 22050), (48000, 8000), (48000, 44100), (44100, 48000), (44100, 16000),
    (11025, 32000), (8000, 48000), (31999, 32000), (48001, 48000), (44099, 44100),
    (12347, 24000), (11003, 11025), (37001, 12000), (50003, 22050), (65537, 44100),
    (88200, 24000), (96001, 11025), (22050, 48000), (24000, 16000), (375, 48000),
    (376, 48000), (4001, 44100), (44100, 32000), (48150, 48000), (47850, 48000),
    (96000, 8000), (14700, 11025),
]
VECTORS = [b'none', b'sse2', b'avx2', b'avx512', b'auto']
CHUNKS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 15, 16, 17, 23, 29, 31, 32, 33, 34, 35,
          36, 37, 38, 39, 40, 41, 43, 47, 63, 64, 65, 127, 255, 257, 575, 576,
          577, 1151, 1152, 1153, 4093, 8191]
EDGES = [1, 15, 16, 17, 31, 32, 33, 575, 576, 577, 1151, 1152, 1153, 2303, 2304, 2305]
CAP = 131072


def cases():
    """Cover four bitrate modes, five CPU settings, filter and frame boundaries."""
    for k, ((src, dst), vbr, vector) in enumerate(itertools.product(RATES, [0, 4, 3, 2], VECTORS)):
        tracks = 3 if (k // 5 + k % 5) % 7 == 0 else 1
        yield src, dst, vbr, vector, src * 3 // 8 + 113 + k % 97, tracks, 'mixed'
    for k, ((src, dst), ns) in enumerate(itertools.product([RATES[0], RATES[3], RATES[15]], EDGES)):
        yield src, dst, (0, 4)[k % 2], VECTORS[k % 5], ns, 1, 'mixed'
    for k, ((src, dst), vector) in enumerate(itertools.product(RATES[3:11], VECTORS)):
        yield src, dst, (0, 4)[k % 2], vector, 2305, 1, 'single'


@functools.cache
def noise():
    """Return bursts, anticorrelated channels, impulses, quiet tails and silence."""
    x = 4711
    samples = [[], []]
    for i in range(max(spec[4] for spec in cases())):
        x = (1664525 * x + 1013904223) & 0xffffffff
        a = x - (1 << 31)
        b = ((x * 48271) & 0xffffffff) - (1 << 31)
        region = (i // 947) % 6
        if region == 1:
            a, b = 0, 0
        elif region == 2:
            b = -a
        elif region == 3:
            a, b = a >> 19, b >> 19
        elif region == 4:
            b = a
        if i % 1153 == 0:
            a, b = -(1 << 31), (1 << 31) - 1
        samples[0].append(a)
        samples[1].append(b)
    return samples


@functools.cache
def pcm(api):
    """Convert full-range integer noise to the selected public PCM layout."""
    source = noise()
    if 'interleaved' in api:
        source = [itertools.chain.from_iterable(zip(*source))]

    def scale(x):
        """Map one signed 32-bit sample into this API's full-scale range."""
        if 'ieee' in api:
            return x / (1 << 31)
        if 'float' in api:
            return x / 65536
        if 'int' in api:
            return x
        if api == '_long2':
            return x << 32
        return x >> 16

    data = [list(map(scale, channel)) for channel in source]
    return [(APIS[api] * len(vals))(*vals) for vals in data]


def bind(path):
    """Load one shared object and declare the signatures from include/lame.h."""
    lib = C.CDLL(str(path))

    def proto(name, result, *args):
        """Set a function's return and argument types."""
        f = getattr(lib, name)
        f.restype, f.argtypes = result, args

    proto('lame_init', P)
    for name in ('init_params', 'init_bitstream', 'close'):
        proto('lame_' + name, I, P)
    for name in ('in_samplerate out_samplerate num_channels mode VBR brate VBR_mean_bitrate_kbps '
                 'quality bWriteVbrTag findReplayGain nogap_total nogap_currentindex').split():
        proto('lame_set_' + name, I, P, I)
    proto('lame_set_num_samples', I, P, C.c_ulong)
    proto('lame_set_VBR_quality', I, P, F)
    proto('lame_set_scale_left', I, P, F)
    proto('lame_set_vector_routines', I, P, S)
    proto('lame_get_vector_routines', S, P)
    for name in ('frameNum mf_samples_to_encode size_mp3buffer encoder_delay encoder_padding '
                 'framesize totalframes RadioGain out_samplerate mode VBR bWriteVbrTag').split():
        proto('lame_get_' + name, I, P)
    for name in ('bitrate', 'samplerate'):
        proto('lame_get_' + name, I, I, I)
    for name in APIS:
        inputs = [P] if 'interleaved' in name else [P, P]
        proto('lame_encode_buffer' + name, I, P, *inputs, I, P, I)
    for name in ('flush', 'flush_nogap'):
        proto('lame_encode_' + name, I, P, P, I)
    for name in ('bitrate_hist', 'block_type_hist', 'stereo_mode_hist'):
        proto('lame_' + name, None, P, P)
    for name in ('id3v2_tag', 'id3v1_tag', 'lametag_frame'):
        proto('lame_get_' + name, Z, P, P, Z)
    proto('id3tag_set_title', None, P, S)
    proto('id3tag_add_v2', None, P)
    return lib


def check_frames(lib, audio, dst, frames):
    """Parse every audio frame, excluding tags, and require exact byte coverage."""
    offset = 0
    assert frames > 0
    for _ in range(frames):
        sync, flags, info, _ = audio[offset:offset + 4]
        assert sync == 255 and flags & 0xe6 == 0xe2
        version = {3: 1, 2: 0, 0: 2}[(flags >> 3) & 3]
        assert lib.lame_get_samplerate(version, (info >> 2) & 3) == dst
        kbps = lib.lame_get_bitrate(version, info >> 4)
        assert kbps > 0
        offset += (144000 if version == 1 else 72000) * kbps // dst + ((info >> 1) & 1)
    assert offset == len(audio), (offset, len(audio))


def encode(lib, k, spec):
    """Collect per-call lengths, counters, audio bytes, tags and histograms."""
    src, dst, vbr, vector, count, tracks, pattern = spec
    channels, mode = [(1, 3), (2, 0), (2, 1), (2, 3), (2, 1)][(k + k // 5) % 5]
    api = list(APIS)[k % (7 if channels == 1 else 11)]
    buf = C.create_string_buffer(CAP)
    g = lib.lame_init()
    assert g
    bitrate = 128 if dst >= 32000 else 64 if dst >= 16000 else 32
    tags = tracks == 1 and k % 3 != 0
    settings = dict(in_samplerate=src, out_samplerate=dst, num_channels=channels, mode=mode,
                    VBR=vbr, quality=[0, 2, 5, 7, 9][(k // 4) % 5], vector_routines=vector,
                    bWriteVbrTag=int(tags), findReplayGain=int(tags and count > src // 5))
    if tracks == 1:
        settings['num_samples'] = count
    if vbr == 0:
        settings['brate'] = bitrate
    elif vbr == 3:
        settings['VBR_mean_bitrate_kbps'] = bitrate
    else:
        settings['VBR_quality'] = [0.5, 2.25, 4.0, 6.75, 8.5][(k // 7) % 5]
    if k % 4 == 1:
        settings['scale_left'] = 0.753
    for name, value in settings.items():
        assert getattr(lib, 'lame_set_' + name)(g, value) == 0, (name, value)
    if tags:
        lib.id3tag_set_title(g, b'Synthetic PCM')
        lib.id3tag_add_v2(g)
    assert lib.lame_init_params(g) == 0
    actual = lib.lame_get_vector_routines(g)
    assert actual and (vector == b'auto' or vector == actual)
    assert dst == lib.lame_get_out_samplerate(g)
    config = (actual, lib.lame_get_mode(g), lib.lame_get_VBR(g), lib.lame_get_framesize(g),
              lib.lame_get_totalframes(g) if tracks == 1 else None)
    perform = getattr(lib, 'lame_encode_buffer' + api)
    buffers = pcm(api)
    stride = 2 if 'interleaved' in api else 1
    assert count * stride <= len(buffers[0])

    def tag(name):
        """Fetch a nonempty tag into the output buffer and copy its exact bytes."""
        size = getattr(lib, 'lame_get_' + name)(g, buf, CAP)
        assert 0 < size <= CAP, (name, size)
        return buf[:size]

    history = []
    position = 0
    for track in range(tracks):
        if track:
            assert lib.lame_init_bitstream(g) == 0
        if tracks > 1:
            assert lib.lame_set_nogap_total(g, tracks) == 0
            assert lib.lame_set_nogap_currentindex(g, track) == 0
        end = count * (track + 1) // tracks
        calls, data = [], bytearray()
        for step, chunk in enumerate(itertools.cycle(CHUNKS)):
            if position == end:
                break
            if pattern == 'single':
                chunk = 1
            elif k % 3 == 1:
                chunk = 1 + ((step * 109 + k) % 79)
            length = min(end - position, chunk)
            args = [C.byref(a, position * stride * C.sizeof(APIS[api])) for a in buffers]
            n = perform(g, *args, length, buf, CAP)
            assert 0 <= n <= CAP, (position, length, n)
            calls.append((length, n, lib.lame_get_frameNum(g), lib.lame_get_mf_samples_to_encode(g)))
            data.extend(buf[:n])
            position += length
        final = track == tracks - 1
        queued = lib.lame_get_size_mp3buffer(g)
        flush = lib.lame_encode_flush if final else lib.lame_encode_flush_nogap
        n = flush(g, buf, CAP)
        assert 0 <= n <= CAP, ('flush', n)
        data.extend(buf[:n])
        frames = lib.lame_get_frameNum(g)
        hist = []
        for key, size in [('bitrate', 14), ('block_type', 6), ('stereo_mode', 4)]:
            counts = (I * size)()
            getattr(lib, 'lame_' + key + '_hist')(g, counts)
            hist.append(tuple(counts))
        assert sum(hist[0]) == frames
        head = tag('id3v2_tag') if tags else b''
        tail = tag('id3v1_tag') if tags else b''
        lame = tag('lametag_frame') if tags and lib.lame_get_bWriteVbrTag(g) else b''
        assert data.startswith(head) and data.endswith(tail)
        check_frames(lib, data[len(head) + len(lame):len(data) - len(tail)], dst, frames)
        metadata = (queued, n, frames, lib.lame_get_encoder_delay(g), lib.lame_get_encoder_padding(g),
                    lib.lame_get_RadioGain(g) if settings['findReplayGain'] else None, hist)
        history.append((calls, bytes(data), metadata, head, tail, lame))
    assert position == count and lib.lame_encode_flush(g, buf, CAP) == 0
    assert lib.lame_close(g) == 0
    return api, config, history


def run_worker(path, selected):
    """Send results to the parent process, loading one library per process."""
    lib = bind(path)
    for k, spec in enumerate(cases()):
        if selected is not None and k != selected:
            continue
        try:
            record = encode(lib, k, spec)
        except Exception:
            print(f'Failed {path}, case {k}, {spec}', file=sys.stderr)
            raise
        marshal.dump((k, record), sys.stdout.buffer)


def difference(first, second):
    """Describe the first differing field and offset without dumping whole files."""
    for j, (old, new) in enumerate(zip(first[2], second[2])):
        for field, a, b in zip(['calls', 'MP3', 'metadata', 'ID3v2', 'ID3v1', 'LAME'], old, new):
            if a != b:
                i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                return f'track {j}, {field}[{i}] {a[i:i+1]!r} vs {b[i:i+1]!r}'
    return 'configuration or track count'


def compare(paths, selected):
    """Compare each revision to the original using exact byte equality."""
    expected = {}
    required = {i for i, _ in enumerate(cases()) if selected in (None, i)}
    assert required, 'no matching case'
    for index, path in enumerate(paths):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        cmd = [sys.executable, '-B', __file__, '--worker', str(path)]
        if selected is not None:
            cmd.extend(['--case', str(selected)])
        with subprocess.Popen(cmd, stdout=subprocess.PIPE) as child:
            seen = set()
            while True:
                try:
                    k, record = marshal.load(child.stdout)
                except EOFError:
                    break
                assert k not in seen
                seen.add(k)
                if index == 0:
                    expected[k] = record
                elif expected[k] != record:
                    child.terminate()
                    why = difference(expected[k], record)
                    raise SystemExit(f'DIFF {path}, --case {k} {list(cases())[k]} {why}')
            assert child.wait() == 0, path
        assert seen == required
        assert digest == hashlib.sha256(path.read_bytes()).hexdigest(), f'{path} changed during run'
        print(f'{path.parents[2].name} {digest} {len(seen)} cases', flush=True)
    rows = [track for _, _, history in expected.values() for track in history]
    print(f'Equal across all three: {len(expected)} sessions, {len(rows)} tracks, '
          f'{len(rows) - len(expected)} nogap flushes, {sum(len(r[0]) for r in rows)} encode calls, '
          f'{sum(len(r[1]) for r in rows)} MP3 bytes, {sum(r[2][2] for r in rows)} frames, '
          f'{sum(bool(r[5]) for r in rows)} LAME tags, {len({a for a, _, _ in expected.values()})} PCM APIs, '
          f'{sorted({c[0].decode() for _, c, _ in expected.values()})}')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run with assertions enabled')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('builds', nargs='*', type=Path, metavar='BUILD')
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--case', type=int)
    args = parser.parse_args()
    if args.worker:
        run_worker(args.worker, args.case)
    else:
        if len(args.builds) != 3:
            parser.error('specify ORIGINAL PREVIOUS CANDIDATE build directories')
        libraries = [(d / 'libmp3lame/.libs/libmp3lame.so.0').resolve(strict=True) for d in args.builds]
        if any(a.samefile(b) for a, b in itertools.combinations(libraries, 2)):
            parser.error('builds must use three distinct libraries')
        compare(libraries, args.case)
