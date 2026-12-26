/*
 *      MP3 quantization of xr^(3/4), AVX-512 intrinsics functions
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
 * \brief The AVX-512 form of the quantization loop
 *        (quantize_lines_xrpow_avx512()).
 */

/*
 *  A permutation of two registers selects from the first 32 adjustments.
 *  If any lane needs a later entry, the gather reads the full table.
 *
 *  What this tier adds over the narrower ones is not only the width - it is
 *  that the leftovers need no separate code.  The mask registers make a short
 *  pass a first-class case, so where the other tiers step down through a
 *  narrower block and then a scalar pair, this reaches the end of the run in
 *  the same loop it started.  That matters here more than the width does:
 *  these runs are short, so the drain was a large part of the work rather
 *  than a rounding error at the end of it.
 *
 *  A masked load also reads no memory in its inactive lanes, so running off
 *  the end of the array is not merely harmless, it does not happen.
 *
 *  Every value is computed exactly as the scalar loop computes it - a gather
 *  is a load, and the arithmetic around it is elementwise - so this tier and
 *  the AVX2 one and the SSE2 one and the C one all produce the same output.
 */

#ifdef HAVE_CONFIG_H
# include <config.h>
#endif

#include "lame.h"
#include "machine.h"
#include "encoder.h"
#include "util.h"
#include "lame_intrin.h"


#ifdef HAVE_AVX512_INTRINSICS

#include <immintrin.h>
# include "xmm_quant_kernel.h"

AVX512_FUNCTION void
quantize_lines_xrpow_avx512(unsigned int l, FLOAT istep, const FLOAT * xr, int *ix,
                            const FLOAT * const adj)
{
    __m512 const vistep = _mm512_set1_ps(istep);
    /* The caller's accounting is fours and then an optional pair, which comes
       to every value but the last one of an odd run.  Since the loop body is
       elementwise, consuming exactly that many in one sweep computes the same
       values the block-by-block form does, and leaves the same last value of
       an odd run untouched. */
    unsigned int const n = l & ~1u;
    unsigned int i = 0;

    for (; i + 16 <= n; i += 16) {
        __m512 const x = _mm512_mul_ps(_mm512_loadu_ps(xr + i), vistep);
        __m512i const r = _mm512_cvttps_epi32(x);
        __m512 const a =
            _mm512_cmplt_epu32_mask(r, _mm512_set1_epi32(32)) == 0xffffu
                ? _mm512_permutex2var_ps(_mm512_loadu_ps(adj), r, _mm512_loadu_ps(adj + 16))
                : _mm512_i32gather_ps(r, adj, 4);

        _mm512_storeu_si512((void *) (ix + i),
                            _mm512_cvttps_epi32(_mm512_add_ps(x, a)));
    }
    if (i < n) {
        __mmask16 const k = (__mmask16) ((1u << (n - i)) - 1u);
        __m512 const x = _mm512_mul_ps(_mm512_maskz_loadu_ps(k, xr + i), vistep);
        __m512i const r = _mm512_cvttps_epi32(x);
        __m512 const a = _mm512_mask_i32gather_ps(_mm512_setzero_ps(), k, r, adj, 4);

        _mm512_mask_storeu_epi32(ix + i, k,
                                 _mm512_cvttps_epi32(_mm512_add_ps(x, a)));
    }
}

/**
 * @internal
 * @brief Reconstruct four magnitudes from 32 register entries.
 * @param x Scaled magnitudes. Both indices must fit the short table.
 * @param adj0,adj1 Rounding adjustments.
 * @param recon0,recon1 Reconstruction values multiplied by the trial step.
 * @return Four positive or zero reconstructed magnitudes.
 */
static inline AVX512_FUNCTION __m128
reconstruct4_avx512(__m128 x, __m512 adj0, __m512 adj1, __m512 recon0, __m512 recon1)
{
    __m512i const index = _mm512_castsi128_si512(_mm_cvttps_epi32(x));
    __m128 const a = _mm512_castps512_ps128(_mm512_permutex2var_ps(adj0, index, adj1));
    __m512i const code = _mm512_castsi128_si512(_mm_cvttps_epi32(_mm_add_ps(x, a)));
    return _mm512_castps512_ps128(_mm512_permutex2var_ps(recon0, code, recon1));
}

/**
 * @internal
 * @brief Calculate band noise with 32-entry tables and the SSE2 reduction.
 * @param xr,xr34 Spectral values and their absolute magnitudes to the 3/4 power.
 * @param bw Number of spectral lines.
 * @param sfpow,sfpow34 Reconstruction and quantization scales.
 * @param adj,pw43 Adjustment and power tables, including index zero.
 * @return Sum of squared errors.
 */
AVX512_FUNCTION FLOAT
calc_sfb_noise_x34_avx512(const FLOAT *xr, const FLOAT *xr34, unsigned int bw, FLOAT sfpow,
                          FLOAT sfpow34, const FLOAT *adj, const FLOAT *pw43)
{
    __m128 const abs_mask = _mm_castsi128_ps(_mm_set1_epi32(0x7fffffff));
    __m128 const scale = _mm_set1_ps(sfpow34);
    __m512 const step = _mm512_set1_ps(sfpow);
    __m512 const adj0 = _mm512_loadu_ps(adj);
    __m512 const adj1 = _mm512_loadu_ps(adj + 16);
    __m512 const recon0 = _mm512_mul_ps(step, _mm512_loadu_ps(pw43));
    __m512 const recon1 = _mm512_mul_ps(step, _mm512_loadu_ps(pw43 + 16));
    __m128 acc = _mm_setzero_ps();

    for (; bw >= 4; bw -= 4) {
        __m128 const x = _mm_mul_ps(_mm_loadu_ps(xr34), scale);
        __m128 const p = reconstruct4_avx512(x, adj0, adj1, recon0, recon1);
        __m128 const d = _mm_sub_ps(_mm_and_ps(_mm_loadu_ps(xr), abs_mask), p);
        acc = _mm_add_ss(acc, hsum_pinned_sse2(_mm_mul_ps(d, d)));
        xr += 4;
        xr34 += 4;
    }
    if (bw) {
        __m128i const keep = _mm_cmpgt_epi32(_mm_set1_epi32((int)bw), _mm_setr_epi32(0, 1, 2, 3));
        __m128 const x = _mm_mul_ps(_mm_maskload_ps(xr34, keep), scale);
        __m128 const p = reconstruct4_avx512(x, adj0, adj1, recon0, recon1);
        __m128 const mag = _mm_and_ps(_mm_maskload_ps(xr, keep), abs_mask);
        __m128 const d = _mm_and_ps(_mm_sub_ps(mag, p), _mm_castsi128_ps(keep));
        acc = _mm_add_ss(acc, hsum_pinned_sse2(_mm_mul_ps(d, d)));
    }
    return _mm_cvtss_f32(acc);
}

#endif /* HAVE_AVX512_INTRINSICS */
