"""Find smaller candidates for listening among measured standard VBR settings.

Check each lossless track and every supplied passage against its V0 result.
The output is a CSV of suggestions. This never encodes or changes any audio.
"""
import argparse
import csv
from pathlib import Path
import sys

from quality_report import MODELS, PROFILES, SCREEN, change, order, read, validate


DEFAULT = ('V0.0625', 'V0.125', 'V0.25', 'V0.3125', 'V0.375')
CHOICES = [name for name, flags in PROFILES.items() if flags == ['-' + name]]


def compare(tracks, grids, i, name):
    """Return the lowest change in either model, including the whole track."""
    def grades(table, key, ref):
        return [change(table[key], table[ref], 'odg_' + model) for model in MODELS]

    basic, advanced = grades(tracks, (i, name), (i, 'V0'))
    worst = min(basic, advanced)
    count = 0
    for windows, clips in grids:
        for track, offset in clips:
            if track == i:
                worst = min(worst, *grades(windows, (i, name, offset), (i, 'V0', offset)))
                count += 1
    orig = int(tracks[i, 'V0']['mp3_bytes'])
    size = int(tracks[i, name]['mp3_bytes'])
    return dict(file_index=i, profile=name, v0_bytes=orig, selected_bytes=size,
                saved_pct=round(100 * (1 - size / orig), 4), basic_delta=basic,
                advanced_delta=advanced, passages_checked=count, worst_delta=worst)


def select(tracks, windows, profiles):
    """Require complete coverage at every duration and prefer V0 on size ties."""
    names = {'V0', *profiles}
    if not windows or not names.issubset(CHOICES):
        raise ValueError('Choose standard VBR settings and at least one passage table')
    grids = []
    ids = [i for (i, p), row in tracks.items() if p == 'V0' and row['codec'] == 'flac']
    for table in windows:
        included = {p for _, p, _ in table}
        if names - included:
            raise ValueError(f'Missing passage results for {sorted(names - included)}')
        subset = {k: row for k, row in tracks.items() if k[1] in included or k[1] == 'repeat'}
        _, _, _, clips = validate(subset, table)
        grids.append((table, clips))

    result = []
    for i in sorted(ids):
        choices = [compare(tracks, grids, i, p) for p in sorted(names, key=order)]
        passing = (row for row in choices if row['worst_delta'] >= SCREEN)
        result.append(min(passing, key=lambda row: row['selected_bytes']))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tracks', type=Path)
    parser.add_argument('windows', type=Path, nargs='+')
    parser.add_argument('--profiles', choices=CHOICES, nargs='+', default=DEFAULT)
    args = parser.parse_args()
    try:
        rows = select(read(args.tracks), [read(p, windows=True) for p in args.windows],
                      args.profiles)
    except (KeyError, OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    output = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator='\n')
    output.writeheader()
    output.writerows(rows)
    before = sum(r['v0_bytes'] for r in rows)
    after = sum(r['selected_bytes'] for r in rows)
    print(f'{len(rows)} FLAC inputs, {before} to {after} bytes, {100 * (1 - after / before):.2f}% saved. '
          'Check by listening before adopting these settings.', file=sys.stderr)


if __name__ == '__main__':
    main()
