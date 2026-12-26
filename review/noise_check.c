/**
 * @file
 * Check the VBR screening bound directly, including every quantizer boundary.
 * Include the implementation to exercise private functions without exporting them.
 */
#include "vbrquantize.c"
#include "lame_global_flags.h"

static unsigned long checks, minima, vector_sums;

/**
 * @brief Compare with the previous eight-step search over all quantizer gains.
 * @param peak Largest magnitude raised to the 3/4 power.
 * @return The first legal step or the saturation value.
 */
static int
check_minimum(FLOAT peak)
{
    int expected = GLOBAL_GAIN_MAX;
    int sf = 128;
    for (int delta = 64;; delta >>= 1) {
        FLOAT const scaled = ipow20[sf] * peak;
        if (scaled <= IXMAX_VAL) {
            expected = sf;
            sf -= delta;
        } else {
            sf += delta;
        }
        if (delta == 0)
            break;
    }
    int const actual = find_lowest_scalefac(peak);
    if (actual != expected) {
        fprintf(stderr, "Peak %g gave step %d instead of %d\n", (double)peak, actual, expected);
        exit(1);
    }
    ++minima;
    return actual;
}

/**
 * @brief Compare the computed bound to all three full noise reductions.
 * @param xr Spectral coefficients of one band.
 * @param n Coefficients in the band.
 * @param trial First step to try, or zero to check every legal step.
 * @param impl Enabled vector implementation, or the scalar path.
 */
static void
check_band(const FLOAT *xr, unsigned int n, int trial, vector_impl_t impl)
{
    FLOAT xr34[SAMPLES_PER_GRANULE];
    unsigned int i;
    int sf, minimum;
    for (i = 0; i < n; ++i) {
        FLOAT const x = fabsf(xr[i]);
        xr34[i] = sqrtf(x * sqrtf(x));
    }
    minimum = check_minimum(vec_max_c(xr34, n));
    for (sf = trial ? trial : minimum + 1; sf <= GLOBAL_GAIN_MAX; ++sf) {
        int step;
        if (sf <= minimum)
            continue;
        FLOAT const limit = band_noise_limit(n, (uint8_t)sf, (uint8_t)minimum);
        for (step = sf - 1; step <= sf + 1 && step <= GLOBAL_GAIN_MAX; ++step) {
            FLOAT const noise =
                calc_sfb_noise_x34(xr, xr34, n, (uint8_t)step, (uint8_t)minimum, impl);
#if defined(LAME_SSE2_BASELINE_MATH) && !TAKEHIRO_IEEE754_HACK
            if (impl >= VECTOR_IMPL_AVX2 && n >= CALC_SFB_NOISE_VECTOR_MIN &&
                step - minimum >= 43) {
                FLOAT const ref = calc_sfb_noise_x34(xr, xr34, n, (uint8_t)step, (uint8_t)minimum,
                                                     VECTOR_IMPL_SSE2);
                for (vector_impl_t tier = VECTOR_IMPL_AVX2; tier <= impl; ++tier) {
                    if (tier == VECTOR_IMPL_AVX2 && step - minimum < 55)
                        continue;
                    FLOAT const got =
                        calc_sfb_noise_x34(xr, xr34, n, (uint8_t)step, (uint8_t)minimum, tier);
                    if (memcmp(&got, &ref, sizeof(ref)) != 0) {
                        fprintf(stderr, "Noise mismatch at tier %d, width %u, min %d, step %d\n",
                                (int)tier, n, minimum, step);
                        exit(1);
                    }
                    ++vector_sums;
                }
            }
#endif
            if (!(noise <= limit)) {
                fprintf(stderr, "Exceeded bound at %u lines, min %d, trial %d, step %d, %g > %g\n",
                        n, minimum, sf, step, (double)noise, (double)limit);
                exit(1);
            }
            ++checks;
        }
        if (trial)
            break;
    }
}

/**
 * @brief Sweep scale, line count and both neighbors of each rounding boundary.
 * @return Zero on success or a nonzero status for a failed check.
 */
int
main(void)
{
    static unsigned int const widths[] = { 1, 2, 3, 4, 6, 7, 8, 9, 16, 31, 48, 96, 192, 576 };
    FLOAT xr[SAMPLES_PER_GRANULE];
    lame_t gfp = lame_init();
    if (!gfp || lame_init_params(gfp) != 0)
        return 2;
    check_minimum(0);
    for (int sf = 1; sf <= GLOBAL_GAIN_MAX; ++sf) {
        FLOAT above = IXMAX_VAL / ipow20[sf], below = above;
        check_minimum(above);
        for (int j = 0; j < 8; ++j) {
            above = nextafterf(above, FLOAT_MAX);
            below = nextafterf(below, 0);
            check_minimum(above);
            check_minimum(below);
        }
    }
    for (int k = 0; k < PRECALC_SIZE; ++k) {
        if (!(adj43[k] >= 0.4f && adj43[k] <= 0.6f)) {
            fprintf(stderr, "Out-of-range quantizer adjustment at index %d\n", k);
            return 1;
        }
    }
    vector_impl_t const impl = vector_implementation(gfp->internal_flags);
    for (int sf = 2; sf <= GLOBAL_GAIN_MAX; ++sf) {
        FLOAT const scale = POW20(sf - 1);
        for (int k = 0; k < IXMAX_VAL; ++k) {
            FLOAT const middle = scale * ((pow43[k] + pow43[k + 1]) * 0.5f);
            xr[0] = nextafterf(middle, 0.f);
            xr[1] = middle;
            xr[2] = nextafterf(middle, FLOAT_MAX);
            for (int j = 3; j < 9; ++j)
                xr[j] = -xr[j - 3];
            check_band(xr, 9, sf, VECTOR_IMPL_NONE);
            check_band(xr, 9, sf, impl);
        }
        for (size_t w = 0; w < dimension_of(widths); ++w) {
            for (unsigned int j = 0; j < widths[w]; ++j)
                xr[j] = scale * pow43[IXMAX_VAL - 1 - (j * 179) % IXMAX_VAL];
            check_band(xr, widths[w], 0, VECTOR_IMPL_NONE);
            check_band(xr, widths[w], 0, impl);
        }
    }
    (void)lame_close(gfp);
    printf("%lu minimum steps matched, %lu small-table sums matched SSE2\n", minima, vector_sums);
    printf("%lu VBR noise sums within bound\n", checks);
    return checks == 0;
}
