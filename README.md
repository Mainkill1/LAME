# LAME

Independent source snapshot of the [LAME MP3 encoder](https://lame.sourceforge.io/) for encoder-library integration and testing. This is not an official upstream repository.

- Upstream release: [LAME 4.1](https://sourceforge.net/projects/lame/files/lame/4.1/) (2026-12-09)
- Source archive: `lame-4.1.tar.gz`
- Downloaded archive SHA-256: `9e429838b6f7d222c1c8b13aba22adf51a3dbb5e85ef835a1a9dc3d17967bb11`
- Original upstream documentation: [README](README), [API](API), [INSTALL](INSTALL), [ChangeLog](ChangeLog).

The archive checksum identifies the original import. This tree includes encoder optimizations and an optional [batch converter](misc/lame_batch.py). See the [testing guide](review/README.md) for benchmark, byte comparison and listening tools.

## High-quality MP3 conversion

Use `-V0` for the highest VBR quality. On Linux, build the encoder and convert a folder of recordings with these commands. Replace `input-folder` with your source directory.

~~~bash
mkdir -p build
(cd build && ../configure --disable-decoder && make -j8)
python3 -B misc/lame_batch.py --encoder ./build/frontend/lame -j 8 -V0 -o mp3-out input-folder
~~~

The converter needs Python 3.9 or later. Install FFmpeg and FFprobe for FLAC or Ogg Vorbis. A single WAV can go directly to `./build/frontend/lame -V0 input.wav output.mp3`. Keep your lossless originals.

The converter omits source metadata and artwork. For smaller MP3s, [compare VBR settings](review/README.md#compare-quality-and-size) on your own recordings. Changing the VBR setting changes the audio. The encoder optimizations preserve the original bitstream at the same settings in the tests described there.

## Integration

The upstream copyright notices are retained. See [COPYING](COPYING), [LICENSE](LICENSE) and individual source-file notices. For integration, prefer a separate, replaceable encoder-only shared library. This source snapshot is not a determination that every file is licensed identically and does not alter upstream rights. See the [upstream FFT licensing discussion](https://sourceforge.net/p/lame/mailman/message/59436779/) before binary redistribution. No binary build is published here.
