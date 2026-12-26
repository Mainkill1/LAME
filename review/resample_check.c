/* Internal regression check for a Linux static build. Link with --wrap=calloc.
 * Write the call boundaries, fractional time and raw filter results to stdout
 * for cmp. Print allocation counts to stderr.
 * The irregular inputs exercise state transitions. They are never timed.
 */
#include <config.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lame.h"
#include "machine.h"
#include "encoder.h"
#include "util.h"

#define CHECK(test)                                                                                \
    do {                                                                                           \
        if (!(test)) {                                                                             \
            fprintf(stderr, "Failed %s\n", #test);                                                 \
            exit(2);                                                                               \
        }                                                                                          \
    } while (0)

static int calls, tracking, fail_first;
static size_t bytes;

void *__real_calloc(size_t count, size_t width);

/**
 * @brief Count allocations only during fill_buffer and optionally fail the first.
 * @param count array length.
 * @param width element size in bytes.
 * @return the actual allocation or null for the simulated failure.
 */
void *
__wrap_calloc(size_t count, size_t width)
{
    if (tracking) {
        ++calls;
        bytes += count * width;
        if (fail_first && calls == 1)
            return NULL;
    }
    return __real_calloc(count, width);
}

/**
 * @brief Emit filter results for uneven blocks including short history updates.
 * @param in_rate source sample rate in Hz.
 * @param out_rate output sample rate in Hz.
 * @param channels one or two.
 * @param retry force an allocation failure before the stream starts.
 * @param blocks number of uneven input blocks.
 */
static void
check_rate(int in_rate, int out_rate, int channels, int retry, int blocks)
{
    enum { max_input = 2048, max_output = 1152 };
    static const int sizes[] = { 1,   2,  5,  19, 37, 113,  1152, 1600, 333,
                                 512, 31, 32, 33, 1,  1024, 5,    2048 };
    static sample_t samples[2][max_input], dst[2][max_output];
    sample_t *output[2] = { dst[0], dst[1] };
    uint32_t rng = 45712;
    int produced = 0;
    lame_t gf = lame_init();
    CHECK(gf);
    CHECK(!lame_set_num_channels(gf, channels));
    CHECK(!lame_set_in_samplerate(gf, in_rate));
    CHECK(!lame_set_out_samplerate(gf, out_rate));
    CHECK(!lame_init_params(gf));
    lame_internal_flags *gfc = gf->internal_flags;
    gfc->sv_enc.mf_size = 0;
    calls = 0;
    bytes = 0;
    if (retry) {
        sample_t const *input[2] = { samples[0], samples[1] };
        int used, count;
        fail_first = tracking = 1;
        int result = fill_buffer(gfc, output, input, 50, &used, &count);
        tracking = fail_first = 0;
        CHECK(result < 0 && calls > 0);
        calls = 0;
        bytes = 0;
    }

    for (int block = 0; block < blocks; ++block) {
        int const len = sizes[block % (sizeof(sizes) / sizeof(*sizes))];
        for (int i = 0; i < len; ++i) {
            for (int ch = 0; ch < channels; ++ch) {
                rng = rng * 1664525u + 1013904223u;
                samples[ch][i] = (int)(rng >> 16) - 32768;
            }
        }
        for (int pos = 0; pos < len;) {
            sample_t const *input[2] = { samples[0] + pos, samples[1] + pos };
            int used, count;
            tracking = 1;
            int result = fill_buffer(gfc, output, input, len - pos, &used, &count);
            tracking = 0;
            CHECK(result == 0 && (used > 0 || count > 0));
            CHECK(used >= 0 && used <= len - pos && count >= 0 && count <= max_output);
            /* Even mono calls must return samples at the same boundaries.
             * The original tree kept one double per channel. Compare the
             * first one with the shared time in the newer trees. */
            CHECK(fwrite(&used, sizeof(used), 1, stdout) == 1);
            CHECK(fwrite(&count, sizeof(count), 1, stdout) == 1);
            CHECK(fwrite(&gfc->sv_enc.itime, sizeof(double), 1, stdout) == 1);
            pos += used;
            produced += count;
            for (int ch = 0; ch < channels; ++ch)
                CHECK(fwrite(dst[ch], sizeof(sample_t), count, stdout) == (size_t)count);
        }
    }
    CHECK(produced > 0);
    fprintf(stderr, "%d -> %d / %d  calls=%d   bytes=%zu   pcm=%d\n", in_rate, out_rate, channels,
            calls, bytes, produced);
    CHECK(!lame_close(gf));
}

/**
 * @brief Compare the same stream shapes across original and patched builds.
 * @param argc,argv With --wide exercise 27 input rates at all nine output rates.
 * @return zero on success.
 */
int
main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--wide")) {
        int const inputs[] = { 4000,  8000,  11025,  12000,  16000,  22050,  24000, 32000, 44100,
                               48000, 88200, 96000,  176400, 192000, 384000, 44101, 47999, 32001,
                               16001, 22049, 352800, 22500,  12500,  64000,  5000,  12345, 73728 };
        int const outputs[] = { 8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000 };
        for (size_t i = 0; i < dimension_of(inputs); ++i)
            for (size_t j = 0; j < dimension_of(outputs); ++j)
                for (int ch = 1; ch <= 2; ++ch)
                    check_rate(inputs[i], outputs[j], ch, 0, 63);
        CHECK(!fflush(stdout));
        return 0;
    }
    CHECK(argc == 1);
    const int rates[][2] = { { 48000, 44100 }, { 44100, 48000 }, { 96000, 48000 }, { 44100, 22050 },
                             { 22050, 44100 }, { 44100, 44100 }, { 44101, 44100 }, { 44099, 44100 },
                             { 16000, 48000 }, { 8000, 48000 },  { 48000, 8000 },  { 8001, 8000 },
                             { 11025, 16000 } };
    fprintf(stderr, "state=%zu\n", sizeof(lame_internal_flags));
    for (size_t pair = 0; pair < sizeof(rates) / sizeof(*rates); ++pair)
        for (int ch = 1; ch <= 2; ++ch)
            check_rate(rates[pair][0], rates[pair][1], ch, 0, 150);
    check_rate(48000, 44100, 2, 1, 150);
    CHECK(!fflush(stdout));
    return 0;
}
