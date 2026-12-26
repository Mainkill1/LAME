"""Integration checks for the optional batch converter. Set LAME to a built CLI."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
LAME = Path(os.environ.get("LAME", HERE.parent / "frontend/lame")).resolve()
WAVE = HERE.parent / "testcase.wav"


class ConvertTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / "album"
        self.source.mkdir()
        self.output = self.root / "mp3"

    def convert(self, *args, success=True, encoder=LAME, env=None):
        """Invoke the command as a user would, including its output checks."""
        proc = subprocess.run(
            [sys.executable, "-B", HERE / "lame_batch.py", "--encoder", encoder,
             "-o", self.output, *args],
            capture_output=True, text=True, timeout=30, cwd=self.root, env=env,
        )
        self.assertEqual(proc.returncode == 0, success, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc

    def test_parallel_matches_direct(self):
        names = ["01 artist's song", "-02 $a & b", "03 étude"]
        for name in names:
            shutil.copyfile(WAVE, self.source / (name + ".WAV"))
        (self.source / "cover.txt").write_text("ignored")
        self.convert("-j", "2", self.source)
        ref = self.root / "single.mp3"
        subprocess.run([LAME, "--quiet", "-V2", WAVE, ref], check=True)
        self.assertEqual({p.stem for p in self.output.iterdir()}, set(names))
        for track in self.output.iterdir():
            self.assertEqual(track.read_bytes(), ref.read_bytes())
        for name in names:
            self.assertEqual((self.source / (name + ".WAV")).read_bytes(), WAVE.read_bytes())

    def test_cbr_and_resample_match_direct(self):
        self.convert("-b", "64", "--resample", "22.05", WAVE)
        ref = self.root / "single.mp3"
        subprocess.run([LAME, "--quiet", "-b", "64", "--resample", "22.05", WAVE, ref],
                       check=True)
        self.assertEqual((self.output / "testcase.mp3").read_bytes(), ref.read_bytes())

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
    def test_standard_headers_match_probe(self):
        from lame_batch import decoder_command, inspect, probe

        formats = [("16.flac", ["-c:a", "flac", "-sample_fmt", "s16"]),
                   ("24.flac", ["-c:a", "flac", "-sample_fmt", "s32"])]
        codecs = subprocess.check_output(["ffmpeg", "-v", "error", "-encoders"])
        if b"libvorbis" in codecs:
            formats.append(("mono.ogg", ["-c:a", "libvorbis", "-ac", "1"]))
        for name, options in formats:
            with self.subTest(name=name):
                src = self.source / name
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", WAVE, *options, src],
                               check=True)
                expected = probe(src)
                track = (src, self.output / "track.mp3")
                with patch("lame_batch.probe", side_effect=AssertionError("extra ffprobe process")):
                    duration, _, _, command = inspect(track)
                self.assertAlmostEqual(duration, float(expected["duration"]), delta=1e-6)
                self.assertEqual(command, decoder_command(src, expected))

                # A truncated header or unmatched last page must use the general probe.
                data = src.read_bytes()
                if name.endswith(".ogg"):
                    end = data.rindex(b"OggS")
                    data = data[:end + 14] + bytes([data[end + 14] ^ 1]) + data[end + 15:]
                else:
                    data = data[:25]
                src.write_bytes(data)
                with patch("lame_batch.probe", return_value=expected) as fallback:
                    inspect(track)
                    fallback.assert_called_once_with(src)

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
    def test_local_recordings_match_direct(self):
        from lame_batch import probe
        by_format = {}
        for source in sorted((HERE.parent / "test-media").glob("*")):
            if source.suffix.lower() in (".flac", ".ogg"):
                info = probe(source)
                key = info["codec_name"], info.get("bits_per_raw_sample")
                by_format.setdefault(key, source)
        if not by_format:
            self.skipTest("no local recordings")
        self.convert("-j", "3", "--abr", "96", *by_format.values())
        for source in by_format.values():
            pcm = self.root / "single.wav"
            ref = self.root / "single.mp3"
            info = probe(source)
            fmt = {"16": "pcm_s16le", "24": "pcm_s24le"}.get(
                info.get("bits_per_raw_sample"), "pcm_f32le")
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", source,
                            "-map", "0:a:0", "-map_metadata", "-1", "-c:a", fmt,
                            "-fflags", "+bitexact", pcm], check=True)
            subprocess.run([LAME, "--quiet", "--abr", "96", pcm, ref], check=True)
            self.assertEqual((self.output / (source.stem + ".mp3")).read_bytes(), ref.read_bytes())
            pcm.unlink()
            ref.unlink()

    @unittest.skipUnless(os.name == "posix", "uses shell fixtures")
    def test_stream_decoder_failure_is_not_published(self):
        # A decoder may emit an entire WAV and then report a failed integrity check.
        source = self.source / "track.flac"
        source.touch()
        for program, script in (
            ("ffprobe", """echo '{"streams":[{"codec_name":"flac","channels":2,"bits_per_raw_sample":"16"}]}'"""),
            ("ffmpeg", 'for last do :; done\n'
                       'if test "$last" = pipe:1; then cat "$INPUT_WAVE"; else cp "$INPUT_WAVE" "$last"; fi\n'
                       'exit 1'),
            ("encoder", 'for arg do input=$last; last=$arg; done\n'
                        'test "$input" = - || exit 93\n'
                        'cat > "$last" && touch encoder-finished'),
        ):
            exe = self.root / program
            exe.write_text("#!/bin/sh\n" + script + "\n")
            exe.chmod(0o700)
        env = dict(os.environ, INPUT_WAVE=str(WAVE),
                   PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        self.convert(source, success=False, encoder=self.root / "encoder", env=env)
        self.assertTrue((self.root / "encoder-finished").exists())
        self.assertFalse(list(self.output.iterdir()))

    def test_existing_output_stops_the_batch(self):
        self.output.mkdir()
        keep = self.output / "testcase.mp3"
        keep.write_bytes(b"keep")
        other = self.source / "new.wav"
        shutil.copyfile(WAVE, other)
        self.convert(other, WAVE, success=False)
        self.assertEqual(list(self.output.iterdir()), [keep])
        self.assertEqual(keep.read_bytes(), b"keep")

    def test_duplicate_stems_stop_the_batch(self):
        other = self.source / "TestCase.WAV"
        shutil.copyfile(WAVE, other)
        self.convert(other, WAVE, success=False)
        self.assertFalse(list(self.output.glob("*")))

    def test_invalid_input_and_options(self):
        for args in [(self.source,), ("-j", "0", WAVE), ("-V2", "-b128", WAVE),
                     ("-Vnan", WAVE), ("-b0", WAVE), ("--resample", "nan", WAVE),
                     (self.root / "missing.wav",), (HERE / "test_lame_batch.py",)]:
            with self.subTest(args=args):
                self.convert(*args, success=False)
                self.assertFalse(list(self.output.glob("*")))

    def test_reject_silent_rate_changes(self):
        # The CLI can accept an invalid rate by falling back to another one.
        for args in [("--resample", "50"), ("--resample", "44.9"),
                     ("--abr", "7"), ("--abr", "321"), ("-b", "127")]:
            with self.subTest(args=args):
                self.convert(*args, WAVE, success=False)
                self.assertFalse(self.output.exists())

    def test_rate_in_hz(self):
        self.convert("--resample", "48000", "-V0", WAVE)
        ref = self.root / "single.mp3"
        subprocess.run([LAME, "--quiet", "--resample", "48", "-V0", WAVE, ref],
                       check=True)
        self.assertEqual((self.output / "testcase.mp3").read_bytes(), ref.read_bytes())

    def test_bad_wav_does_not_publish_partial_file(self):
        bad = self.source / "broken.wav"
        bad.write_bytes(WAVE.read_bytes()[:140])
        self.convert("-j", "2", WAVE, bad, success=False)
        self.assertEqual(list(self.output.iterdir()), [self.output / "testcase.mp3"])

    @unittest.skipUnless(os.name == "posix", "uses a shell fixture")
    def test_child_failure_empty_output_and_late_collision(self):
        child = self.root / "fake-encoder"
        target = self.output / "testcase.mp3"
        for commands in ('printf partial > "$last"; exit 1', ': > "$last"',
                         'printf candidate > "$last"; printf keep > mp3/testcase.mp3'):
            with self.subTest(commands=commands):
                child.write_text('#!/bin/sh\nfor last do :; done\n' + commands + '\n')
                child.chmod(0o700)
                self.convert(WAVE, success=False, encoder=child)
                if "keep" in commands:
                    self.assertEqual(target.read_bytes(), b"keep")
                    target.unlink()
                self.assertFalse(list(self.output.iterdir()))


if __name__ == "__main__":
    unittest.main()
