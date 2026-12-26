"""Exercise the quality tools with generated tables and no media files."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import compact_check
import listen
import quality_plan as plan
import quality_report as report
import quality_windows as passages


HERE = Path(__file__).resolve().parent


def fixture(folder, length, profiles):
    """Use two lossless tracks with a problem in one short passage."""
    tracks, windows = [], []
    for track in (1, 2):
        for name, size in [('V0', 1000), ('repeat', 1000), ('V1', 900), ('V2', 800)]:
            same = int(name in ('V0', 'repeat'))
            tracks.append(dict(file_index=track, codec='flac', profile=name, samples=44100 * 20,
                               frames=100, mp3_bytes=size, spare_bytes=0,
                               same_mp3_as_v0=same, same_pcm_as_v0=same,
                               sdr_left_db=20, sdr_right_db=20, odg_basic=0, odg_advanced=0))
            if name not in profiles:
                continue
            for start in range(0, 20, length):
                bad = name == 'V2' and track == 2 and start == 5
                windows.append(dict(file_index=track, profile=name, start_48k=start * passages.RATE,
                                    samples_48k=length * passages.RATE,
                                    odg_basic=0, odg_advanced=-0.2 if bad else 0))
    for filename, rows in [('tracks.csv', tracks), (f'windows-{length}.csv', windows)]:
        with (folder / filename).open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


class QualityReport(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        fixture(folder, 10, ['V0', 'V1', 'V2'])
        fixture(folder, 5, ['V0', 'V2'])
        self.tracks = report.read(folder / 'tracks.csv')
        self.windows = report.read(folder / 'windows-10.csv', windows=True)
        self.short = folder / 'windows-5.csv'
        self.out = folder / 'report'
        self.command = [sys.executable, '-B', HERE / 'quality_report.py', folder / 'tracks.csv',
                        folder / 'windows-10.csv', '-o', self.out]

    def test_report(self):
        subprocess.run(self.command, check=True, capture_output=True)
        with (self.out / 'sizes.csv').open() as stream:
            totals = {row['profile']: int(row['bytes']) for row in csv.DictReader(stream)
                      if row['sources'] == 'all'}
        self.assertEqual(totals, {'V0': 2000, 'repeat': 2000, 'V1': 1800, 'V2': 1600})
        with (self.out / 'scores.csv').open() as stream:
            self.assertEqual([r['either_flagged_windows'] for r in csv.DictReader(stream)],
                             ['0', '0', '0'])
        page = (self.out / 'compare.html').read_bytes()
        self.assertNotEqual(subprocess.run(self.command, capture_output=True).returncode, 0)
        self.assertEqual((self.out / 'compare.html').read_bytes(), page)

    def test_passage_lengths_in_chart(self):
        command = self.command + ['--extra-windows', self.short]
        self.assertNotEqual(subprocess.run(command + [self.short], capture_output=True).returncode, 0)
        self.assertFalse(self.out.exists())
        subprocess.run(command, check=True, capture_output=True)
        page = (self.out / 'compare.html').read_text(encoding='utf-8')
        data = json.loads(page.split('id="study">', 1)[1].split('</script>', 1)[0])
        self.assertEqual((data['duration'], data['clips'], len(data['items'])), (10, 4, 3))
        short, = data['extra']
        self.assertEqual((short['duration'], short['clips'], len(short['items'])), (5, 8, 2))
        item = next(i for i in short['items'] if i['profile'] == 'V2')
        self.assertEqual((item['either_flagged_windows'], item['advanced_track'],
                          item['advanced_start_s'], item['seconds']), (1, 2, 5, 5))

    def test_track_selection(self):
        short = report.read(self.short, windows=True)
        before = plan.select(self.tracks, [self.windows], ['V1', 'V2'])
        after = plan.select(self.tracks, [self.windows, short], ['V2'])
        self.assertEqual([r['profile'] for r in before], ['V2', 'V2'])
        self.assertEqual([r['profile'] for r in after], ['V2', 'V0'])
        self.assertEqual(sum(r['passages_checked'] for r in after), 12)
        with self.assertRaises(ValueError):
            plan.select(self.tracks, [self.windows, short], ['V1'])
        with self.assertRaises(ValueError):
            plan.select(self.tracks, [self.windows], ['V0_lp19'])

    def test_incomplete_measurements(self):
        key = next(k for k in self.tracks if k[1] == 'repeat')
        wrong = {**self.tracks, key: {**self.tracks[key], 'same_mp3_as_v0': '0'}}
        with self.assertRaises(ValueError):
            report.validate(wrong, self.windows)
        partial = self.windows.copy()
        del partial[next(k for k in partial if k[1] != 'V0')]
        with self.assertRaises(ValueError):
            report.validate(self.tracks, partial)
        key = next(k for k in self.windows if k[1] == 'V0')
        broken = {**self.windows, key: {**self.windows[key], 'samples_48k': '1'}}
        with self.assertRaises(ValueError):
            report.validate(self.tracks, broken)

    def test_screen_is_strict(self):
        # Decimal differences on the cutoff must survive floating-point rounding.
        for grade, flagged in [('0.099', True), ('0.100', False), ('0.101', False)]:
            delta = report.change({'score': grade}, {'score': '0.150'}, 'score')
            self.assertEqual(delta < report.SCREEN, flagged)
        with self.assertRaises(ValueError):
            report.change({'score': 'nan'}, {'score': '0'}, 'score')

    def test_short_tails(self):
        width = 12 * passages.RATE
        for count in (1, width - 1, width, 2 * width - 1, 2 * width, 2 * width + 1):
            sizes = list(passages.windows(count, 12))
            self.assertEqual(sum(sizes), count)
            self.assertEqual(sizes[:-1], [width] * (len(sizes) - 1))
            self.assertTrue(min(count, width) <= sizes[-1] < 2 * width)

    def test_private_listening_file(self):
        with TemporaryDirectory() as scratch:
            output = Path(scratch) / 'listen.html'
            listen.write_private(output, 'audio')
            if os.name == 'posix':
                self.assertEqual(output.stat().st_mode & 0o077, 0)
            with self.assertRaises(FileExistsError):
                listen.write_private(output, 'another test')
            self.assertEqual(output.read_text(), 'audio')

    def test_full_profile_list(self):
        # The same --profiles list should work in both measurement commands.
        names = ['V1', 'V0', 'V1', 'repeat', 'q0', 'V0.375']
        self.assertEqual(passages.scored_profiles(names), ['V0', 'V1', 'V0.375'])

    def test_music_checksum(self):
        # A valid tag checksum alone does not verify the subsequent audio.
        stream = bytearray(417 * 2)
        stream[:4] = stream[417:421] = b'\xff\xfb\x90\x64'
        stream[156:160] = b'LAME'
        stream[184:188] = len(stream).to_bytes(4, 'big')
        for start, end, dest in ((417, len(stream), 188), (0, 190, 190)):
            crc = 0
            for byte in stream[start:end]:
                crc ^= byte
                for _ in range(8):
                    crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
            stream[dest:dest + 2] = crc.to_bytes(2, 'big')
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / 'test.mp3'
            path.write_bytes(stream)
            compact_check.tag(path)
            stream[-1] ^= 1
            path.write_bytes(stream)
            with self.assertRaises(ValueError):
                compact_check.tag(path)


if __name__ == '__main__':
    unittest.main()
