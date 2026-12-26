"""Summarize completed size_quality.py and quality_windows.py measurements."""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import mean, median

from size_quality import PROFILES


MODELS = ('basic', 'advanced')
SCREEN = -0.050


def read(path, windows=False):
    """Require one row per track, setting and optional excerpt."""
    data = {}
    with path.open(newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['profile']
            key = (int(row['file_index']), name)
            if windows:
                key += (int(row['start_48k']),)
            if name not in PROFILES or key in data:
                raise ValueError(f'Unexpected or duplicate result for {key}')
            if windows or row['codec'] == 'flac':
                if any(not math.isfinite(float(row['odg_' + m])) for m in MODELS):
                    raise ValueError(f'Incomplete score for {key}')
            data[key] = row
    return data


def order(name):
    """List numeric VBR settings first, then the named experiments."""
    if name == 'q0':
        return (0, 0, 1)
    try:
        return (0, float(name.removeprefix('V')), 0)
    except ValueError:
        return (1, name, 0)


def validate(tracks, windows):
    """Check controls and require full, contiguous coverage of the lossless inputs."""
    ids = sorted({i for i, _ in tracks})
    names = sorted({p for _, p in tracks}, key=order)
    if not {'V0', 'repeat'} <= set(names) or len(tracks) != len(ids) * len(names):
        raise ValueError('Need a full track table with V0 and its repeat')
    for (i, p), row in tracks.items():
        ref = tracks[i, 'V0']
        if (any(row[k] != ref[k] for k in ('codec', 'samples', 'frames'))
                or min(int(row[k]) for k in ('samples', 'frames', 'mp3_bytes')) <= 0):
            raise ValueError(f'Inconsistent stream for track {i}, {p}')
        if p in ('V0', 'repeat', 'q0'):
            if (row['same_mp3_as_v0'] != '1' or row['same_pcm_as_v0'] != '1'
                    or any(row[k] != ref[k] for k in row if k != 'profile')):
                raise ValueError(f'Control mismatch for track {i}, {p}')
    groups = {c: [i for i in ids if tracks[i, 'V0']['codec'] == c] for c in ('flac', 'vorbis')}
    if not groups['flac'] or sum(map(len, groups.values())) != len(ids):
        raise ValueError('Expected FLAC references and optional Vorbis inputs')
    groups['all'] = ids
    scored = [name for name in names if name not in ('q0', 'repeat')]
    clips = sorted((i, t) for i, p, t in windows if p == 'V0')
    end = {i: 0 for i in groups['flac']}
    for i, t in clips:
        count = int(windows[i, 'V0', t]['samples_48k'])
        if t != end.get(i) or count <= 0:
            raise ValueError(f'Invalid excerpt boundary at {i}, {t}')
        end[i] += count
        for p in scored:
            row = windows.get((i, p, t))
            if not row or int(row['samples_48k']) != count:
                raise ValueError(f'Missing or mismatched excerpt at {i}, {p}, {t}')
    if len(windows) != len(clips) * len(scored):
        raise ValueError('Unexpected window rows')
    for i, length in end.items():
        if abs(length - int(tracks[i, 'V0']['samples']) * 48000 / 44100) > 1:
            raise ValueError(f'Incomplete reference for track {i}')
    return groups, names, scored, clips


def size(tracks, group, ids, name):
    """Weight bitrates by duration and space savings by original file size."""
    def total(column, profile=name):
        return sum(int(tracks[i, profile][column]) for i in ids)

    orig = total('mp3_bytes', 'V0')
    actual = total('mp3_bytes')
    savings = [100 * (1 - int(tracks[i, name]['mp3_bytes']) / int(tracks[i, 'V0']['mp3_bytes']))
               for i in ids]
    return dict(profile=name, flags=' '.join(PROFILES[name]), sources=group, bytes=actual,
                kbps=round(352.8 * actual / total('samples'), 4),
                saved_pct=round(100 * (1 - actual / orig), 4),
                min_track_saved_pct=round(min(savings), 4),
                max_track_saved_pct=round(max(savings), 4),
                spare_bytes=total('spare_bytes'), matching_mp3=total('same_mp3_as_v0'),
                matching_pcm=total('same_pcm_as_v0'))


def change(current, reference, metric):
    """Round beyond the scorer's precision before applying the strict cutoff."""
    delta = float(current[metric]) - float(reference[metric])
    if not math.isfinite(delta):
        raise ValueError(f'Nonfinite {metric}')
    return round(delta, 6)


def score(tracks, windows, ids, clips, name):
    """Compare each lossless source and every excerpt to its own V0 result."""
    stats = dict(profile=name)
    flagged = set()
    for model in MODELS:
        key = 'odg_' + model
        full = [change(tracks[i, name], tracks[i, 'V0'], key) for i in ids]
        parts = [(change(windows[i, name, t], windows[i, 'V0', t], key), i, t) for i, t in clips]
        worst, track, start = min(parts)
        below = {(i, t) for delta, i, t in parts if delta < SCREEN}
        flagged.update(below)
        values = dict(mean_delta=round(mean(full), 4), min_delta=min(full), max_delta=max(full),
                      median_window_delta=median(d for d, _, _ in parts), min_window_delta=worst,
                      track=track, start_s=start / 48000, flagged_windows=len(below))
        stats.update({model + '_' + k: v for k, v in values.items()})
    stats['either_flagged_windows'] = len(flagged)
    stats['mean_sdr_delta_db'] = round(mean(
        change(tracks[i, name], tracks[i, 'V0'], 'sdr_' + channel + '_db')
        for i in ids for channel in ('left', 'right')), 4)
    return stats


def chart_series(clips, sizes, grades, windows):
    """Summarize one division of the recordings, allowing a longer last excerpt."""
    spans = {int(windows[i, 'V0', t]['samples_48k']) for i, t in clips
             if (i, 'V0', t + int(windows[i, 'V0', t]['samples_48k'])) in windows}
    duration = spans.pop() / 48000 if len(spans) == 1 else None
    totals = {row['profile']: row for row in sizes if row['sources'] == 'all'}
    items = []
    for grade in grades:
        name = grade['profile']
        size_row = totals[name]
        model = min(MODELS, key=lambda m: grade[m + '_min_window_delta'])
        key = grade[model + '_track'], name, round(grade[model + '_start_s'] * 48000)
        seconds = min(30, int(windows[key]['samples_48k']) // 48000)
        items.append({**grade, 'seconds': seconds,
                      **{k: size_row[k] for k in ('flags', 'bytes', 'kbps', 'saved_pct')}})
    return dict(duration=duration, clips=len(clips), items=items)


def comparison_page(tracks, groups, clips, sizes, grades, windows, extra_paths):
    """Include only settings with complete results at each measured duration."""
    primary = chart_series(clips, sizes, grades, windows)
    durations = {primary['duration']}
    extra = []
    for path in extra_paths:
        table = read(path, windows=True)
        included = {name for _, name, _ in table}
        subset = {k: v for k, v in tracks.items() if k[1] in included or k[1] == 'repeat'}
        _, _, profiles, parts = validate(subset, table)
        stats = [score(subset, table, groups['flac'], parts, name) for name in profiles]
        series = chart_series(parts, sizes, stats, table)
        if not primary['duration'] or not series['duration'] or series['duration'] in durations:
            raise ValueError('Use distinct, regular passage lengths for multiple charts')
        durations.add(series['duration'])
        extra.append(series)
    study = dict(tracks=len(groups['all']), flac=len(groups['flac']), **primary, extra=extra)
    template = Path(__file__).with_name('compare.html').read_text(encoding='utf-8')
    marker = '<script type="application/json" id="study">{}</script>'
    if template.count(marker) != 1:
        raise ValueError('Missing comparison template marker')
    data = json.dumps(study, separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    return template.replace(marker, marker.replace('{}', data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tracks', type=Path)
    parser.add_argument('windows', type=Path)
    parser.add_argument('-o', '--output', type=Path, help='new CSV and HTML report directory')
    parser.add_argument('--extra-windows', nargs='+', type=Path, default=[],
                        help='add alternate passage lengths to the interactive chart')
    args = parser.parse_args()
    if args.extra_windows and not args.output:
        parser.error('--extra-windows requires an output directory')
    try:
        tracks = read(args.tracks)
        windows = read(args.windows, windows=True)
        groups, names, scored, clips = validate(tracks, windows)
        sizes = [size(tracks, group, ids, name) for name in names
                 for group, ids in groups.items() if ids]
        grades = [score(tracks, windows, groups['flac'], clips, name) for name in scored]
        if args.output:
            page = comparison_page(tracks, groups, clips, sizes, grades, windows, args.extra_windows)
            args.output.mkdir()
            for filename, data in [('sizes.csv', sizes), ('scores.csv', grades)]:
                with (args.output / filename).open('x', newline='') as stream:
                    writer = csv.DictWriter(stream, list(data[0]), lineterminator='\n')
                    writer.writeheader()
                    writer.writerows(data)
            (args.output / 'compare.html').write_text(page, encoding='utf-8')
    except (KeyError, OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))

    totals = {row['profile']: row for row in sizes if row['sources'] == 'all'}
    print(f"Setting             MB    Saved    Worst Basic   Worst Adv.  Flagged / {len(clips)}")
    for row in grades:
        name = row['profile']
        total = totals[name]
        print(f"{name:<14} {total['bytes']/1e6:7.3f}  {total['saved_pct']:6.2f}%"
              f"      {row['basic_min_window_delta']:+.3f}       {row['advanced_min_window_delta']:+.3f}"
              f"     {row['either_flagged_windows']:4d}")


if __name__ == '__main__':
    main()
