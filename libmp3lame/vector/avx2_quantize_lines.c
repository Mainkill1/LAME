/*
 *      MP3 quantization of xr^(3/4), AVX2 intrinsics functions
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
 * \brief The AVX2 form of the quantization loop (quantize_lines_xrpow_avx2()).
 */

/*
 *  Many blocks use only the first eight adjustments. When all eight
 *  indices fit in three bits a single permutation selects those entries.
 *  Otherwise the gather reads the same table with full-width indices.
 *
 *  Every value is computed exactly as the scalar loop computes it - a gather
 *  is a load, and the arithmetic around it is elementwise - so this tier and
 *  the SSE2 one and the C one all produce the same output.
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

#include "xmm_quant_kernel.h"

AVX2_FUNCTION void
quantize_lines_xrpow_avx2(unsigned int l, FLOAT istep, const FLOAT * xr, int *ix,
                          const FLOAT * const adj)
{
    __m256 const vistep = _mm256_set1_ps(istep);
    __m128 const histep = _mm_set1_ps(istep);
    unsigned int remaining;

    /* Same accounting as the scalar loop: blocks of four, then an optional
       pair.  This tier takes two blocks at a time and hands the odd block
       back to the narrower form. */
    l = l >> 1;
    remaining = l % 2;
    l = l >> 1;

    while (l >= 2) {
        __m256 const x = _mm256_mul_ps(_mm256_loadu_ps(xr), vistep);
        __m256i const r = _mm256_cvttps_epi32(x);
        __m256 const a = _mm256_testz_si256(r, _mm256_set1_epi32(~7))
                             ? _mm256_permutevar8x32_ps(_mm256_loadu_ps(adj), r)
                             : _mm256_i32gather_ps(adj, r, 4);

        _mm256_storeu_si256((__m256i *) ix, _mm256_cvttps_epi32(_mm256_add_ps(x, a)));
        xr += 8;
        ix += 8;
        l -= 2;
    }
    if (l) {
        __m128 const x = _mm_mul_ps(_mm_loadu_ps(xr), histep);
        __m128 const a = _mm_i32gather_ps(adj, _mm_cvttps_epi32(x), 4);

        _mm_storeu_si128((__m128i *) ix, _mm_cvttps_epi32(_mm_add_ps(x, a)));
        xr += 4;
        ix += 4;
    }
    if (remaining) {
        quant_pair_c(istep, xr, ix, adj);
    }
}

/**
 * @internal
 * @brief Reconstruct four magnitudes from 8 register entries.
 * @param x Scaled magnitudes. Both indices must fit the short table.
 * @param adj Rounding adjustments.
 * @param recon Reconstruction values multiplied by the trial step.
 * @return Four positive or zero reconstructed magnitudes.
 */
static inline AVX2_FUNCTION __m128
reconstruct4_avx2(__m128 x, __m256 adj, __m256 recon)
{
    __m256i const index = _mm256_castsi128_si256(_mm_cvttps_epi32(x));
    __m128 const a = _mm256_castps256_ps128(_mm256_permutevar8x32_ps(adj, index));
    __m256i const code = _mm256_castsi128_si256(_mm_cvttps_epi32(_mm_add_ps(x, a)));
    return _mm256_castps256_ps128(_mm256_permutevar8x32_ps(recon, code));
}

/**
 * @internal
 * @brief Calculate band noise with 8-entry tables and the SSE2 reduction.
 * @param xr,xr34 Spectral values and their absolute magnitudes to the 3/4 power.
 * @param bw Number of spectral lines.
 * @param sfpow,sfpow34 Reconstruction and quantization scales.
 * @param adj,pw43 Adjustment and power tables, including index zero.
 * @return Sum of squared errors.
 */
AVX2_FUNCTION FLOAT
calc_sfb_noise_x34_avx2(const FLOAT *xr, const FLOAT *xr34, unsigned int bw, FLOAT sfpow,
                        FLOAT sfpow34, const FLOAT *adj, const FLOAT *pw43)
{
    __m128 const abs_mask = _mm_castsi128_ps(_mm_set1_epi32(0x7fffffff));
    __m128 const scale = _mm_set1_ps(sfpow34);
    __m256 const step = _mm256_set1_ps(sfpow);
    __m256 const adjustment = _mm256_loadu_ps(adj);
    __m256 const recon = _mm256_mul_ps(step, _mm256_loadu_ps(pw43));
    __m128 acc = _mm_setzero_ps();

    for (; bw >= 4; bw -= 4) {
        __m128 const x = _mm_mul_ps(_mm_loadu_ps(xr34), scale);
        __m128 const p = reconstruct4_avx2(x, adjustment, recon);
        __m128 const d = _mm_sub_ps(_mm_and_ps(_mm_loadu_ps(xr), abs_mask), p);
        acc = _mm_add_ss(acc, hsum_pinned_sse2(_mm_mul_ps(d, d)));
        xr += 4;
        xr34 += 4;
    }
    if (bw) {
        __m128i const keep = _mm_cmpgt_epi32(_mm_set1_epi32((int)bw), _mm_setr_epi32(0, 1, 2, 3));
        __m128 const x = _mm_mul_ps(_mm_maskload_ps(xr34, keep), scale);
        __m128 const p = reconstruct4_avx2(x, adjustment, recon);
        __m128 const mag = _mm_and_ps(_mm_maskload_ps(xr, keep), abs_mask);
        __m128 const d = _mm_and_ps(_mm_sub_ps(mag, p), _mm_castsi128_ps(keep));
        acc = _mm_add_ss(acc, hsum_pinned_sse2(_mm_mul_ps(d, d)));
    }
    return _mm_cvtss_f32(acc);
}

#endif /* HAVE_AVX2_INTRINSICS */
