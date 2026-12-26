/* In-memory encoder timing for the 44.1 kHz stereo review corpus. */
#define _POSIX_C_SOURCE 200809L
#include <lame.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/**
 * @brief Encode one raw stereo float file and print elapsed seconds.
 * @param argc argument count including the executable.
 * @param argv executable, native or cbr, raw float input, MP3 output.
 * @return zero after a successful encode and write.
 */
int
main(int argc, char **argv)
{
    enum { channels = 2, rate = 44100, block = 16384 };
    struct timespec start, end;
    FILE *fp;
    float *pcm = NULL;
    unsigned char *mp3 = NULL;
    lame_t lame = NULL;
    long bytes;
    int frames, capacity, pos, used = 0, count, result = EXIT_FAILURE;
    size_t tag;
    double seconds;

    if (argc != 4 || (strcmp(argv[1], "native") && strcmp(argv[1], "cbr")))
        return EXIT_FAILURE;
    fp = fopen(argv[2], "rb");
    if (!fp || fseek(fp, 0, SEEK_END))
        goto done;
    bytes = ftell(fp);
    if (bytes <= 0 || bytes > INT_MAX || bytes % (channels * sizeof(float)))
        goto done;
    rewind(fp);
    frames = (int)(bytes / (channels * sizeof(float)));
    pcm = malloc((size_t)bytes);
    capacity = frames * 2 + 16384;
    mp3 = malloc((size_t)capacity);
    if (!pcm || !mp3 || fread(pcm, 1, (size_t)bytes, fp) != (size_t)bytes)
        goto done;
    fclose(fp);
    fp = NULL;

    if (clock_gettime(CLOCK_MONOTONIC, &start))
        goto done;
    lame = lame_init();
    if (!lame || lame_set_num_channels(lame, channels) || lame_set_num_samples(lame, frames) ||
        lame_set_in_samplerate(lame, rate) || lame_set_out_samplerate(lame, rate) ||
        lame_set_findReplayGain(lame, 0) || lame_set_bWriteVbrTag(lame, 1))
        goto done;
    lame_set_write_id3tag_automatic(lame, 0);
    if (!strcmp(argv[1], "native")) {
        if (lame_set_VBR(lame, vbr_default) || lame_set_VBR_q(lame, 2))
            goto done;
    } else if (lame_set_VBR(lame, vbr_off) || lame_set_brate(lame, 128)) {
        goto done;
    }
    if (lame_init_params(lame))
        goto done;

    for (pos = 0; pos < frames; pos += block) {
        int const n = frames - pos < block ? frames - pos : block;
        count = lame_encode_buffer_interleaved_ieee_float(lame, pcm + pos * channels, n, mp3 + used,
                                                          capacity - used);
        if (count < 0 || count > capacity - used)
            goto done;
        used += count;
    }
    count = lame_encode_flush(lame, mp3 + used, capacity - used);
    if (count < 0 || count > capacity - used)
        goto done;
    used += count;
    tag = lame_get_lametag_frame(lame, mp3, (size_t)used);
    if (!tag || tag >= (size_t)used)
        goto done;
    count = lame_close(lame);
    lame = NULL;
    if (count || clock_gettime(CLOCK_MONOTONIC, &end))
        goto done;
    seconds = (end.tv_sec - start.tv_sec) + (end.tv_nsec - start.tv_nsec) * 1e-9;

    fp = fopen(argv[3], "wb");
    if (!fp || fwrite(mp3, 1, (size_t)used, fp) != (size_t)used)
        goto done;
    if (fflush(fp) || seconds <= 0)
        goto done;
    printf("%.9f\n", seconds);
    result = EXIT_SUCCESS;

done:
    if (lame)
        lame_close(lame);
    if (fp && fclose(fp))
        result = EXIT_FAILURE;
    free(mp3);
    free(pcm);
    if (result)
        fprintf(stderr, "API benchmark failed on %s\n", argv[2]);
    return result;
}
