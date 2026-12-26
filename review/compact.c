/**
 * @file
 * Two-pass storage experiment for compact_check.py. GNU ld wraps the CLI
 * and the new VBR loop. No changes to the normal encoder or public API.
 *
 * One invocation encodes one 44.1 kHz stereo WAV. The ordinary first pass
 * produces a reference MP3 and measures the alternative bit budgets. The
 * second runs the same quantizer with its original reservoir, then hands
 * shorter codes and the planned frame sizes to the normal bitstream writer.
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
#include "quantize.h"
#include "quantize_pvt.h"
#include "tables.h"
#include "reservoir.h"

/* An illegal code costs more than a granule. Even PAIRS penalties fit in int. */
enum { PAIRS = SAMPLES_PER_GRANULE / 2, INVALID = 16384, TABLES = 32 };
typedef int Prices[TABLES];
typedef struct {
    int bits;
    int table;
} Choice;

typedef struct {
    int total;
    int split;
    int first;
    int second;
} Prefix;

/** @brief Compute all code lengths for one pair, including signs and escapes.
 * @param x,y Quantized magnitudes.
 * @param bits Output price for each possible table.
 */
static void
pair_prices(unsigned x, unsigned y, Prices bits)
{
    unsigned const peak = Max(x, y);
    unsigned const index = 16 * Min(x, 15u) + Min(y, 15u);
    unsigned const above = (x >= 15) + (y >= 15);
    bits[0] = peak ? INVALID : 0;
    for (int t = 1; t < 16; ++t) {
        unsigned const n = ht[t].xlen;
        bits[t] = peak < n ? ht[t].hlen[n * x + y] : INVALID;
    }
    for (int t = 16; t < TABLES; ++t)
        bits[t] =
            peak <= 15u + ht[t].linmax ? (int)(ht[t].hlen[index] + ht[t].xlen * above) : INVALID;
}

/** @brief Cache frequent pair costs for the command's single track. */
static Prices small[256];

/** @brief Build prefix sums so a region needs just a subtraction per table.
 * @param ix Input magnitudes.
 * @param last Pair index past the final nonzero coefficient.
 * @param sums Output cumulative bit counts in pair order.
 */
static void
tabulate(const int *ix, int last, Prices *sums)
{
    memset(sums[0], 0, sizeof sums[0]);
    for (int i = 0; i < last; ++i) {
        unsigned const x = ix[2 * i], y = ix[2 * i + 1];
        Prices large;
        const int *bits;
        if ((x | y) < 16)
            bits = small[16 * x + y];
        else {
            pair_prices(x, y, large);
            bits = large;
        }
        for (int t = 0; t < TABLES; ++t)
            sums[i + 1][t] = sums[i][t] + bits[t];
    }
}

/** @brief Find the cheapest legal table in a region.
 * @param from,to Prefix sums at the two endpoints.
 * @return Bit count and table index.
 */
static Choice
cheapest(const int *from, const int *to)
{
    Choice b = { INVALID, 0 };
    for (int t = 0; t < TABLES; ++t) {
        int v = to[t] - from[t];
        if (v < b.bits) {
            b.bits = v;
            b.table = t;
        }
    }
    return b;
}

/** @brief Search all pair-to-quad transitions with a legal prefix division.
 * @param g Encoder.
 * @param gi Quantized granule and channel.
 */
static void
search(lame_internal_flags const *g, gr_info *gi)
{
    Prices sums[PAIRS + 1];
    int quads[2][PAIRS + 2] = { { 0 } };
    const int *ix = gi->quant.l3_enc, *l = g->scalefac_band.l;
    int limit = PAIRS, low;
    gr_huffman *h = &gi->huffman;

    int normal = gi->granule.block_type == NORM_TYPE;
    int const sw = gi->granule.block_type == SHORT_TYPE ? 3 * g->scalefac_band.s[3] / 2
                                                        : l[SWITCHED_REGION0_COUNT + 1] / 2;
    Prefix pre[SBMAX_l];
    /* The final binary region permits groups of four. Test both parities
     * of the first pair, including a possible trailing pair of zeros. */
    while (limit && !(ix[2 * limit - 2] | ix[2 * limit - 1]))
        --limit;
    if (!limit)
        return;
    low = limit;
    while (low && (ix[2 * low - 2] | ix[2 * low - 1]) <= 1)
        --low;
    tabulate(ix, limit, sums);
    /* At each legal third-region start, remember the cheapest division
     * of the complete prefix into two nonempty regions. */
    if (normal) {
        Choice fst[REGION0_COUNT_LIMIT + 1];
        for (int a = 1; a <= REGION0_COUNT_LIMIT && l[a] / 2 < limit; ++a)
            fst[a] = cheapest(sums[0], sums[l[a] / 2]);
        for (int k = 2; k < SBMAX_l && l[k] / 2 < limit; ++k) {
            pre[k] = (Prefix){ INVALID, 0, 0, 0 };
            for (int a = Max(1, k - REGION1_COUNT_LIMIT); a < k && a <= REGION0_COUNT_LIMIT; ++a) {
                Choice mid = cheapest(sums[l[a] / 2], sums[l[k] / 2]);
                int total = fst[a].bits + mid.bits;
                if (total < pre[k].total)
                    pre[k] = (Prefix){ total, a, fst[a].table, mid.table };
            }
        }
    }
    for (int i = limit; i >= low; --i) {
        if (i < limit) {
            if (i + 1 == PAIRS) {
                quads[0][i] = quads[1][i] = INVALID;
                continue;
            }
            int code = 8 * ix[2 * i] + 4 * ix[2 * i + 1] + 2 * ix[2 * i + 2] + ix[2 * i + 3];
            quads[0][i] = quads[0][i + 2] + t32l[code];
            quads[1][i] = quads[1][i + 2] + t33l[code];
        }
        int sel = quads[1][i] < quads[0][i];
        int q = quads[sel][i];
        int cost = h->part2_3_length - q;
        if (cost <= 0)
            continue;
        gr_huffman trial = *h;
        if (normal) {
            if (i <= l[REGION0_COUNT_LIMIT] / 2) {
                Choice one = cheapest(sums[0], sums[i]);
                if (one.bits < cost) {
                    cost = one.bits;
                    trial.region0_count = REGION0_COUNT_LIMIT - 1;
                    trial.region1_count = 0;
                    trial.table_select[0] = one.table;
                    trial.table_select[1] = trial.table_select[2] = 0;
                }
            }
            /* A prefix of just the first band has no internal split. */
            if (i > l[1] / 2 && i <= l[1 + REGION1_COUNT_LIMIT] / 2) {
                Choice a = cheapest(sums[0], sums[l[1] / 2]);
                Choice b = cheapest(sums[l[1] / 2], sums[i]);
                if (a.bits + b.bits < cost) {
                    cost = a.bits + b.bits;
                    trial.region0_count = 0;
                    trial.region1_count = REGION1_COUNT_LIMIT - 1;
                    trial.table_select[0] = a.table;
                    trial.table_select[1] = b.table;
                    trial.table_select[2] = 0;
                }
            }
            for (int k = 2; k < SBMAX_l && l[k] / 2 < i; ++k) {
                if (pre[k].total >= cost)
                    continue;
                Choice tail = cheapest(sums[l[k] / 2], sums[i]);
                int total = pre[k].total + tail.bits;
                if (total < cost) {
                    cost = total;
                    trial.region0_count = pre[k].split - 1;
                    trial.region1_count = k - pre[k].split - 1;
                    trial.table_select[0] = pre[k].first;
                    trial.table_select[1] = pre[k].second;
                    trial.table_select[2] = tail.table;
                }
            }
        } else {
            int cut = Min(sw, i);
            Choice x = cheapest(sums[0], sums[cut]);
            Choice y = cheapest(sums[cut], sums[i]);
            if (x.bits + y.bits < cost) {
                cost = x.bits + y.bits;
                /* The reference may have used only quads, in which case
                 * its long-block boundaries were never initialized. */
                if (gi->granule.block_type != SHORT_TYPE) {
                    trial.region0_count = SWITCHED_REGION0_COUNT;
                    trial.region1_count = SBMAX_l - 2 - SWITCHED_REGION0_COUNT;
                }
                trial.table_select[0] = x.table;
                trial.table_select[1] = y.table;
            }
        }
        if (cost + q < h->part2_3_length) {
            trial.part2_3_length = cost + q;
            trial.count1bits = q;
            trial.count1table_select = sel;
            trial.big_values = 2 * i;
            trial.count1 = 2 * (limit + ((limit - i) & 1));
            *h = trial;
        }
    }
    /* Recount at the boundaries used by the writer. Empty regions
     * need no table lookup. */
    int const end = h->big_values / 2;
    int const first = gi->granule.block_type == SHORT_TYPE ? sw : l[h->region0_count + 1] / 2;
    int const last =
        gi->granule.block_type == SHORT_TYPE ? end : l[h->region0_count + 2 + h->region1_count] / 2;
    int const bounds[4] = { 0, Min(end, first), Min(end, last), end };
    int check = 0;
    for (int k = 0; k < 3; ++k)
        if (bounds[k + 1] > bounds[k]) {
            int const table = resolve_huffman_table(h->table_select[k]);
            check += sums[bounds[k + 1]][table] - sums[bounds[k]][table];
        }
    for (int k = 2 * end; k < h->count1; k += 4) {
        int const pattern = 8 * ix[k] + 4 * ix[k + 1] + 2 * ix[k + 2] + ix[k + 3];
        check += h->count1table_select ? t33l[pattern] : t32l[pattern];
    }
    if (check != h->part2_3_length) {
        fprintf(stderr, "Inconsistent Huffman bit count at frame %d\n", g->ov_enc.frame_number);
        exit(1);
    }
}

extern void __real_VBR_new_iteration_loop(lame_internal_flags *, const FLOAT[2][2], const FLOAT[2],
                                          const III_psy_ratio[2][2]);
extern int __real_lame_main(lame_t gf, int argc, char **argv);

/* Bound the traceback allocation to 100000 * 512 two-byte entries.
 * Reserve a few bytes where possible. An unguarded schedule produced
 * a different decoded tail with one of the two tested decoders. */
enum { CAP = 512, LIMIT = 100000, INFINITE = 1000000000, GUARD = 16 };
static int margin[LIMIT], budget[LIMIT], rate[LIMIT];
static int nframes, writing, frame, original;

/** @brief Minimize total bytes subject to the 9-bit reservoir limit.
 * @return Zero on success.
 */
static int
plan(void)
{
    int prev[CAP], next[CAP], best = 0;
    if (!nframes)
        return 1;
    uint16_t(*route)[CAP] = malloc((size_t)nframes * sizeof(*route));
    if (!route)
        return 1;
    for (int j = 0; j < CAP; ++j)
        prev[j] = j ? INFINITE : 0;
    /* prev[r] is the fewest bytes used before this frame with r spare.
     * A transition pays for a complete frame including its 36-byte header
     * and side information. Keep the rate and predecessor for traceback. */
    for (int i = 0; i < nframes; ++i) {
        for (int j = 0; j < CAP; ++j)
            next[j] = INFINITE;
        for (int b = 1; b <= 14; ++b) {
            int len = 144000 * bitrate_table[1][b] / 44100;
            int delta = len - 36 - budget[i];
            for (int prior = Max(0, -delta); prior < CAP; ++prior) {
                int after = Min(CAP - 1, prior + delta);
                int total = prev[prior] + len;
                if (after >= margin[i] && total < next[after]) {
                    next[after] = total;
                    route[i][after] = (uint16_t)((b << 9) | prior);
                }
            }
        }
        memcpy(prev, next, sizeof prev);
    }
    for (int j = 1; j < CAP; ++j)
        if (prev[j] < prev[best])
            best = j;
    if (prev[best] >= INFINITE) {
        free(route);
        return 1;
    }
    for (int i = nframes - 1; i >= 0; --i) {
        int step = route[i][best];
        rate[i] = step >> 9;
        best = step & 511;
    }
    free(route);
    return best != 0;
}

/** @brief Record minimum frame budgets, then write from the optimal schedule.
 * @param g Encoder, one 44.1 kHz stereo input per process.
 * @param pe Perceptual entropy.
 * @param ms MS energy.
 * @param ratio Masking ratios.
 */
void
__wrap_VBR_new_iteration_loop(lame_internal_flags *g, const FLOAT pe[2][2], const FLOAT ms[2],
                              const III_psy_ratio ratio[2][2])
{
    int physical = g->sv_enc.ResvSize;
    int used = 0, amount = 0, mean;
    if (g->cfg.samplerate_out != 44100 || g->cfg.mode_gr != 2 || g->cfg.channels_out != 2 ||
        g->cfg.sideinfo_len != 36 || g->cfg.free_format || g->cfg.disable_reservoir ||
        g->cfg.buffer_constraint < 8 * (1044 + 511) || g->ov_enc.padding ||
        g->cfg.vbr_min_bitrate_index != 1 || g->cfg.vbr_max_bitrate_index != 14) {
        fprintf(stderr, "Unsupported experiment parameters\n");
        exit(2);
    }
    if (writing) {
        g->l3_side.main_data_begin = original / 8;
        g->sv_enc.ResvSize = original;
    }
    __real_VBR_new_iteration_loop(g, pe, ms, ratio);
    if (g->sv_enc.internal_error)
        return;
    for (int gr = 0; gr < 2; ++gr)
        for (int ch = 0; ch < 2; ++ch) {
            gr_info *gi = &g->l3_side.tt[gr][ch];
            gr_huffman old = gi->huffman;
            used += gi->huffman.part2_3_length + gi->quant.part2_length;
            search(g, gi);
            amount += gi->huffman.part2_3_length + gi->quant.part2_length;
            if (!writing)
                gi->huffman = old;
        }
    if (amount > used || frame >= LIMIT) {
        fprintf(stderr, "Unexpected code length or more than %d frames\n", LIMIT);
        exit(1);
    }
    if (!writing) {
        margin[frame] = Min(GUARD, g->sv_enc.ResvSize / 8);
        budget[frame++] = (amount + 7) / 8;
        return;
    }
    if (frame >= nframes || budget[frame] != (amount + 7) / 8) {
        fprintf(stderr, "Frame budget changed between passes\n");
        exit(4);
    }
    /* Only the packer sees the new reservoir. Restore the original bit
     * allowance before the next psychoacoustic allocation. */
    original = g->sv_enc.ResvSize;
    g->sv_enc.ResvSize = physical;
    g->l3_side.main_data_begin = physical / 8;
    g->ov_enc.bitrate_index = rate[frame++];
    if (ResvFrameBegin(g, &mean) < amount) {
        fprintf(stderr, "Frame budget exceeded\n");
        exit(5);
    }
    for (int gr = 0; gr < 2; ++gr)
        for (int ch = 0; ch < 2; ++ch)
            ResvAdjust(g, &g->l3_side.tt[gr][ch]);
    ResvFrameEnd(g, mean);
}

/** @brief Run both passes in one process for a private test file.
 * @param gf Encoder for the final pass.
 * @param argc,argv Executable, VBR quality, input WAV and two output filenames.
 * @return CLI or planning status.
 */
int
__wrap_lame_main(lame_t gf, int argc, char **argv)
{
    int rc;
    lame_t ref;
    if (argc != 5 || strncmp(argv[1], "-V", 2) || argv[2][0] == '-' || argv[3][0] == '-' ||
        argv[4][0] == '-')
        return 1;
    for (unsigned i = 0; i < 256; ++i)
        pair_prices(i / 16, i % 16, small[i]);
    char *cmd[] = { argv[0], "--quiet", argv[1], argv[2], argv[3], NULL };
    ref = lame_init();
    if (!ref)
        return 1;
    rc = __real_lame_main(ref, 5, cmd);
    lame_close(ref);
    if (rc)
        return rc;
    nframes = frame;
    if (plan()) {
        fprintf(stderr, "No feasible frame schedule or insufficient memory\n");
        return 1;
    }
    cmd[4] = argv[4];
    frame = 0;
    writing = 1;
    rc = __real_lame_main(gf, 5, cmd);
    return rc ? rc : (frame != nframes);
}
