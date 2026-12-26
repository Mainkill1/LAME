/**
 * @file
 * Compare every amplified line and the running peak with the original update.
 */
#include "quantize.c"

/**
 * @brief Check all band widths, both scalefactor steps and four starting peaks.
 * @return Zero on success, nonzero on a difference.
 */
int
main(void)
{
    static const FLOAT factors[] = { IFQSTEP34_FINE, IFQSTEP34_COARSE };
    static const FLOAT initial[] = { 0, 1, 4096, 65536 };
    unsigned int checks = 0;
    uint32_t seed = 1;
    for (int n = 0; n <= SAMPLES_PER_GRANULE; ++n) {
        FLOAT input[SAMPLES_PER_GRANULE + 1];
        for (size_t i = 0; i < dimension_of(input); ++i) {
            seed = seed * 1664525u + 1013904223u;
            input[i] = (i % 11 == 0) ? 0 : (FLOAT)(seed >> 8) / 4096.f;
        }
        for (size_t f = 0; f < dimension_of(factors); ++f) {
            for (size_t p = 0; p < dimension_of(initial); ++p) {
                FLOAT ref[dimension_of(input)], actual[dimension_of(input)];
                FLOAT peak = initial[p], expected = peak;
                memcpy(ref, input, sizeof(input));
                memcpy(actual, input, sizeof(input));
                for (int j = 0; j < n; ++j) {
                    ref[j] *= factors[f];
                    if (ref[j] > expected)
                        expected = ref[j];
                }
                amp_band(actual, n, factors[f], &peak);
                if (memcmp(actual, ref, sizeof(ref)) || memcmp(&peak, &expected, sizeof(peak))) {
                    fprintf(stderr, "Amplification mismatch at width %d\n", n);
                    return 1;
                }
                ++checks;
            }
        }
    }
    printf("%u amplified bands and peaks identical\n", checks);
    return 0;
}
