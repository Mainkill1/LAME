/**
 * @file
 * Exercise the encoder's actual region search on every supported band layout.
 * Compare this log from a baseline and a candidate static library with cmp.
 */
#include <config.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lame.h"
#include "machine.h"
#include "encoder.h"
#include "util.h"
#include "lame_global_flags.h"
#include "quantize_pvt.h"
#include "tables.h"

/**
 * @brief Run the ordinary and best-region searches for one coefficient array.
 * @param gfc An initialized encoder.
 * @param gi The granule containing the input magnitudes.
 */
static void
record(lame_internal_flags *gfc, gr_info *gi)
{
    memset(&gi->huffman, 0, sizeof(gi->huffman));
    gi->huffman.part2_3_length = noquant_count_bits(gfc, gi, NULL);
    if (fwrite(&gi->huffman, sizeof(gi->huffman), 1, stdout) != 1)
        exit(2);
    best_huffman_divide(gfc, gi);
    if (fwrite(&gi->huffman, sizeof(gi->huffman), 1, stdout) != 1)
        exit(2);
}

/**
 * @brief Exercise ties, escape lengths and the alternate count1 boundary.
 * @return Zero on success, nonzero for setup or output errors.
 */
int
main(void)
{
    int const rates[] = { 8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000 };
    int const limits[] = { 0,   1,   2,   3,   4,   5,    6,    7,    8,    9,    13,   14,  15,
                           16,  17,  18,  19,  22,  23,   30,   31,   46,   47,   78,   79,  142,
                           143, 270, 271, 526, 527, 1038, 1039, 2062, 2063, 4110, 4111, 8206 };
    uint32_t state = 19;
    int cases = 0;
    for (unsigned int r = 0; r < dimension_of(rates); ++r) {
        lame_t gf = lame_init();
        gr_info gi;
        if (!gf || lame_set_in_samplerate(gf, rates[r]) != 0 ||
            lame_set_out_samplerate(gf, rates[r]) != 0 || lame_init_params(gf))
            return 2;
        lame_internal_flags *gfc = gf->internal_flags;
        gfc->cfg.use_best_huffman = 0;
        for (int n = 0; n <= SAMPLES_PER_GRANULE; n += 2) {
            for (unsigned int l = 0; l < dimension_of(limits); ++l) {
                memset(&gi, 0, sizeof(gi));
                gi.granule.block_type = NORM_TYPE;
                gi.granule.max_nonzero_coeff = SAMPLES_PER_GRANULE - 1;
                for (int k = 0; k < n; ++k) {
                    state = 1664525u * state + 1013904223u;
                    gi.quant.l3_enc[k] = (int)((state >> 8) % (limits[l] + 1));
                }
                if (n)
                    gi.quant.l3_enc[n - 1] = limits[l];
                record(gfc, &gi);
                ++cases;
                if (n >= 2 && n <= SAMPLES_PER_GRANULE - 2) {
                    gi.quant.l3_enc[n - 2] = 0;
                    gi.quant.l3_enc[n - 1] = 1;
                    record(gfc, &gi);
                    ++cases;
                }
            }
            for (int repeat = 0; repeat < 48; ++repeat) {
                memset(&gi, 0, sizeof(gi));
                gi.granule.block_type = NORM_TYPE;
                gi.granule.max_nonzero_coeff = SAMPLES_PER_GRANULE - 1;
                int lim = 0;
                for (int k = 0; k < n; ++k) {
                    state = 1664525u * state + 1013904223u;
                    if (k % 12 == 0)
                        lim = limits[(state >> 16) % dimension_of(limits)];
                    gi.quant.l3_enc[k] = (int)((state >> 8) % (lim + 1));
                }
                record(gfc, &gi);
                ++cases;
            }
        }
        if (lame_close(gf))
            return 2;
    }
    fprintf(stderr, "%d Huffman region searches\n", cases);
    return fflush(stdout) != 0;
}
