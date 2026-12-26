/*
 *      MP3 Huffman table selection, AVX2 intrinsics functions
 *
 *      Copyright (c) 2026 The LAME project
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Library General Public
 * License as published by the Free Software Foundation; either
 * version 2 of the License, or (at your option) any later version.
 *
 * This library is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.     See the GNU
 * Library General Public License for more details.
 *
 * You should have received a copy of the GNU Library General Public
 * License along with this library; if not, write to the
 * Free Software Foundation, Inc., 59 Temple Place - Suite 330,
 * Boston, MA 02111-1307, USA.
 */

/**
 * \file
 * \internal
 * \brief The AVX2 region maximum and count1 search.
 */

/*
 *  The pair table lookups stay in their SSE2 form. The count1 region
 *  contains only zeros and ones, so eight coefficients form a single
 *  eight-bit index and one lookup supplies both prices.
 */

#ifdef HAVE_CONFIG_H
# include <config.h>
#endif

#include "lame.h"
#include "machine.h"
#include "encoder.h"
#include "util.h"
#include "lame_intrin.h"



#ifdef HAVE_AVX2_INTRINSICS

#include <immintrin.h>

/**
 * @internal
 * @brief Extract one bit per binary magnitude to index two quadruples.
 * @param x Eight magnitudes, all zero or one.
 * @return Index into count1_lengths.
 */
static inline AVX2_FUNCTION int
count1_key(__m256i x)
{
    return _mm256_movemask_ps(_mm256_castsi256_ps(_mm256_slli_epi32(x, 31)));
}

/**
 * @internal
 * @brief Trim trailing zero pairs and count the binary tail eight values at a time.
 * @param ix Quantized magnitudes.
 * @param n Even number of input values.
 * @param lengths Packed costs for all 256 possible binary patterns.
 * @param end Receives the end of the last nonzero pair.
 * @param bits32,bits33 Receive the two bit counts for the groups consumed.
 * @return Number of leading values left for the scalar quadruple scan.
 */
AVX2_FUNCTION int
count1_avx2(const int *ix, int n, const uint16_t *lengths, int *end, int *bits32, int *bits33)
{
    __m256i const high_bits = _mm256_set1_epi32(-2);
    uint32_t sum = 0;
    for (; n >= 8; n -= 8) {
        __m256i const x = _mm256_loadu_si256((const __m256i *)(ix + n - 8));
        if (!_mm256_testz_si256(x, x))
            break;
    }
    while (n >= 2 && !(ix[n - 1] | ix[n - 2]))
        n -= 2;
    *end = n;

    for (; n >= 16; n -= 16) {
        __m256i const a = _mm256_loadu_si256((const __m256i *)(ix + n - 8));
        __m256i const b = _mm256_loadu_si256((const __m256i *)(ix + n - 16));
        if (!_mm256_testz_si256(_mm256_or_si256(a, b), high_bits))
            break;
        sum += lengths[count1_key(a)] + lengths[count1_key(b)];
    }
    if (n >= 8) {
        __m256i const x = _mm256_loadu_si256((const __m256i *)(ix + n - 8));
        if (_mm256_testz_si256(x, high_bits)) {
            sum += lengths[count1_key(x)];
            n -= 8;
        }
    }
    *bits32 = (int)(sum & ((1u << COUNT1_SHIFT) - 1u));
    *bits33 = (int)(sum >> COUNT1_SHIFT);
    return n;
}

/**
 * @internal
 * @brief Find the maximum Huffman magnitude in a region.
 * @param ix,end First magnitude and one past the last.
 * @return The peak, possibly saturated above IXMAX_VAL.
 */
AVX2_FUNCTION int
ix_max_avx2(const int *ix, const int *const end)
{
    if (end - ix < 16) {
        int peak = 0;
        while (ix < end) {
            int const x = *ix++;
            if (peak < x)
                peak = x;
        }
        return peak;
    }

    /* Cover the tail with the last full block. Any overlap with the
     * forward scan leaves the maximum unchanged. */
    const int *const last = end - 16;
    __m256i a = _mm256_loadu_si256((const __m256i *)last);
    __m256i b = _mm256_loadu_si256((const __m256i *)(last + 8));
    for (; ix < last; ix += 16) {
        a = _mm256_max_epi32(a, _mm256_loadu_si256((const __m256i *)ix));
        b = _mm256_max_epi32(b, _mm256_loadu_si256((const __m256i *)(ix + 8)));
    }

    /* Narrow once. The unsigned minimum of the complements locates
     * the largest of the eight remaining magnitudes. */
    __m256i const peaks = _mm256_max_epi32(a, b);
    __m128i const packed =
        _mm_packs_epi32(_mm256_castsi256_si128(peaks), _mm256_extracti128_si256(peaks, 1));
    __m128i const inv = _mm_xor_si128(packed, _mm_set1_epi16(-1));
    return UINT16_MAX - _mm_extract_epi16(_mm_minpos_epu16(inv), 0);
}

#endif /* HAVE_AVX2_INTRINSICS */
