/**
 * @file
 * Test the private Huffman buffer against the general bit writer.
 *
 * Compile this translation unit against the matching static libmp3lame.
 * Including the implementation here keeps the private helpers out of the ABI.
 */
#include "bitstream.c"

enum { SIDE_BYTES = 23, TEST_BYTES = 1024 };

/**
 * @brief Reset the output cursor and schedule headers, including a ring wrap.
 * @param gfc The test encoder.
 * @param data The storage for the output bytes.
 * @param first Number of payload bytes before the first header.
 * @param gap Payload bytes between subsequent headers.
 */
static void
reset(lame_internal_flags *gfc, unsigned char *data, int first, int gap)
{
    int i;
    memset(data, 0xa5, TEST_BYTES);
    gfc->cfg.sideinfo_len = SIDE_BYTES;
    gfc->bs.buf = data;
    gfc->bs.buf_size = TEST_BYTES;
    gfc->bs.buf_byte_idx = -1;
    gfc->bs.buf_bit_idx = 0;
    gfc->bs.totbit = 0;
    gfc->sv_enc.w_ptr = MAX_HEADER_BUF - 1;
    for (i = 0; i < 16; ++i) {
        int const slot = (gfc->sv_enc.w_ptr + i) % MAX_HEADER_BUF;
        gfc->sv_enc.header[slot].write_timing = 8 * (first + i * (SIDE_BYTES + gap));
        memset(gfc->sv_enc.header[slot].buf, i + 1, SIDE_BYTES);
    }
}

/**
 * @brief Compare every initial bit offset, pending length and legal code width.
 * @return Zero on success, one for any difference in contents or writer state.
 */
int
main(void)
{
    static lame_internal_flags old, now;
    unsigned char reference[TEST_BYTES], candidate[TEST_BYTES];
    int first, gap, start, pending, width, cases = 0;

    for (first = 0; first <= 9; ++first) {
        for (gap = 1; gap <= 10; gap += 3) {
            for (start = 0; start < 8; ++start) {
                for (pending = 0; pending < 24; ++pending) {
                    for (width = 1; width <= 36; ++width) {
                        HuffmanBuffer buffer = { 0, 0 };
                        unsigned int const prefix = 0x55u & ((1u << start) - 1);
                        unsigned int const seed = 0xdecadeu & ((1u << pending) - 1);
                        uint64_t const word = UINT64_C(0xb396afc55) & ((UINT64_C(1) << width) - 1);
                        int i;
                        reset(&old, reference, first, gap);
                        reset(&now, candidate, first, gap);
                        putbits2(&old, (int)prefix, start);
                        putbits2(&now, (int)prefix, start);
                        putbits2(&old, (int)seed, pending);
                        add_huffman_bits(&now, &buffer, seed, pending);
                        for (i = width; i > 0; --i)
                            putbits2(&old, (int)((word >> (i - 1)) & 1u), 1);
                        add_huffman_bits(&now, &buffer, word, width);
                        flush_huffman_bits(&now, &buffer);
                        ++cases;
                        if (old.bs.totbit != now.bs.totbit ||
                            old.bs.buf_bit_idx != now.bs.buf_bit_idx ||
                            old.bs.buf_byte_idx != now.bs.buf_byte_idx ||
                            old.sv_enc.w_ptr != now.sv_enc.w_ptr ||
                            memcmp(reference, candidate, TEST_BYTES)) {
                            fprintf(stderr,
                                    "Mismatch, first=%d gap=%d offset=%d pending=%d width=%d\n",
                                    first, gap, start, pending, width);
                            return 1;
                        }
                    }
                }
            }
        }
    }
    printf("%d exact Huffman buffer comparisons\n", cases);
    return 0;
}
