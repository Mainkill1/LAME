/**
 * @file
 * @ingroup unit_tests
 * @brief Unit tests for mapping a chosen Huffman table to a table that can be
 *        written (libmp3lame/tables.c).
 *
 * The table search compares candidate tables by their code lengths. It can
 * return table 14. Table 14 has code lengths but no code words, because the
 * standard defines none for it. So any code that writes a chosen table as bits
 * must call resolve_huffman_table() first. This file checks that the result
 * is always a table with code words.
 *
 * The checks read the tables themselves. They do not use a list of the values
 * that the search can return. The search can cost an entry exactly when the
 * entry has code lengths, so it can choose only such an entry. So the test
 * needs no copy of the encoder's candidate tables, and it cannot get out of
 * date when those tables change.
 *
 * The test calls an internal symbol, so it links the static archive.
 */

#ifdef HAVE_CONFIG_H
# include <config.h>
#endif

#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "test_unused.h"

#include "lame.h"
#include "machine.h"
#include "encoder.h"
#include "util.h"
#include "lame_global_flags.h"
#include "quantize_pvt.h"
#include "tables.h"
#include "vector/lame_intrin.h"

/**
 * @brief Checks that every table the search can choose maps to a table with
 *        code words.
 *
 * The search cannot cost an entry without code lengths. So the search never
 * chooses such an entry, and the loop skips it. After the loop, the test
 * checks how many tables it examined. Without this count, a loop that skips
 * every table passes.
 */
static void
test_every_choosable_table_can_be_written(LAME_UNUSED void **state)
{
    unsigned int i;
    int     examined = 0;

    for (i = 0; i < HTN; i++) {
        if (ht[i].hlen == NULL) {
            continue;
        }
        assert_non_null(ht[resolve_huffman_table(i)].table);
        examined++;
    }
    assert_true(examined >= 30);
}

/**
 * @brief Checks that table 14, the only table without code words, maps to
 *        table 16.
 *
 * The standard says that a decoder reads table 16 in place of table 14. So
 * the encoder writes 16 in the side information. It also writes the data
 * with the code words of table 16. One function returns the value for both
 * uses, so the two cannot disagree.
 */
static void
test_the_table_without_codewords_maps_to_sixteen(LAME_UNUSED void **state)
{
    assert_null(ht[14].table);
    assert_non_null(ht[14].hlen);

    assert_int_equal(resolve_huffman_table(14), 16);
}

/**
 * @brief Checks that every other table maps to itself.
 *
 * This includes the two count1 tables at the end of the array.
 */
static void
test_every_other_table_resolves_to_itself(LAME_UNUSED void **state)
{
    unsigned int i;

    for (i = 0; i < HTN; i++) {
        if (i == 14) {
            continue;
        }
        assert_int_equal(resolve_huffman_table(i), i);
    }
}

/**
 * @brief Check the 16 cached lengths for every pair against the codebooks.
 * @param state Unused CMocka fixture.
 */
static void
test_region_lengths(LAME_UNUSED void **state)
{
    lame_t gf = lame_init();
    assert_non_null(gf);
    assert_int_equal(lame_init_params(gf), 0);
    for (int table = 1; table <= 24; ++table) {
        if (table == 4 || (table > 16 && table < 24))
            continue;
        int const slot = table == 16 ? 0 : table == 24 ? 4 : table;
        int const width = table >= 13 ? 16 : (int)ht[table].xlen;
        for (int x = 0; x < 16; ++x) {
            for (int y = 0; y < 16; ++y) {
                int const length = (x < width && y < width) ? ht[table].hlen[x * width + y] : 0;
                assert_int_equal(gf->internal_flags->huff_lengths[x][y][slot], length);
                assert_true(length <= 21);
            }
        }
    }
    assert_int_equal(lame_close(gf), 0);
}

/**
 * @brief Check the bit writer's limit including signs and both escape fields.
 * @param state Unused CMocka fixture.
 */
static void
test_longest_pair(LAME_UNUSED void **state)
{
    unsigned int longest = 0;
    for (int t = 1; t < 32; ++t) {
        if (!ht[t].table)
            continue;
        unsigned int const width = t < 16 ? ht[t].xlen : 16;
        unsigned int const extra = t < 16 ? 0 : ht[t].xlen;
        for (unsigned int x = 0; x < width; ++x)
            for (unsigned int y = 0; y < width; ++y) {
                unsigned int const n = ht[t].hlen[x * width + y] + extra * ((x == 15) + (y == 15));
                if (longest < n)
                    longest = n;
            }
    }
    assert_int_equal(longest, 36);
}

#if defined(HAVE_AVX2_INTRINSICS)
/**
 * @brief Compare both count1 prices and the stopping point with a scalar scan.
 * @param state Unused CMocka fixture.
 */
static void
test_count1_batches(LAME_UNUSED void **state)
{
    lame_t gf = lame_init();
    int ix[SAMPLES_PER_GRANULE];
    assert_non_null(gf);
    assert_int_equal(lame_init_params(gf), 0);
    if (vector_implementation(gf->internal_flags) < VECTOR_IMPL_AVX2) {
        lame_close(gf);
        skip();
    }
    for (int trial = 0; trial < 512; ++trial) {
        int const pattern = trial & 255;
        int const n = SAMPLES_PER_GRANULE - (trial < 256 ? 0 : 2 * (pattern % 8));
        for (int i = 0; i < n; ++i)
            ix[i] = (pattern >> (i % 8)) & 1;
        if (trial < 256) {
            /* Keep every eight-bit index aligned, including the all-zero key. */
            ix[n - 1] = 1;
        } else {
            /* Move the end and the first group containing a larger magnitude. */
            if (pattern % 3)
                ix[pattern] = pattern & 1 ? 2 : IXMAX_VAL;
            for (int i = 0; i < pattern % 35; ++i)
                ix[n - 1 - i] = 0;
        }

        int end, a, b;
        int const stop = count1_avx2(ix, n, gf->internal_flags->count1_lengths, &end, &a, &b);
        int expected_end = n;
        while (expected_end >= 2 && (ix[expected_end - 1] | ix[expected_end - 2]) == 0)
            expected_end -= 2;
        assert_int_equal(end, expected_end);
        int price32 = 0, price33 = 0;
        int i = end;
        for (; i >= 8; i -= 8) {
            int key = 0, peak = 0;
            for (int j = i - 8; j < i; ++j) {
                peak |= ix[j];
                key = key * 2 + (ix[j] & 1);
            }
            if (peak > 1)
                break;
            price32 += t32l[key >> 4] + t32l[key & 15];
            price33 += t33l[key >> 4] + t33l[key & 15];
        }
        assert_int_equal(stop, i);
        assert_int_equal(a, price32);
        assert_int_equal(b, price33);
    }
    lame_close(gf);
}
#endif

int
main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_every_choosable_table_can_be_written),
        cmocka_unit_test(test_the_table_without_codewords_maps_to_sixteen),
        cmocka_unit_test(test_every_other_table_resolves_to_itself),
        cmocka_unit_test(test_region_lengths),
        cmocka_unit_test(test_longest_pair),
#if defined(HAVE_AVX2_INTRINSICS)
        cmocka_unit_test(test_count1_batches),
#endif
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
