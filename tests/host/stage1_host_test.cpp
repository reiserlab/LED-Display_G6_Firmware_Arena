// Host build of the pure headers of the stage 1 firmware work, driven by
// tests/test_stage1_host.py. Each check prints nothing; a failed check prints
// the line and makes the exit status 1. Compiled with the same headers the
// firmware uses, so a change there is tested here without a controller.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>

#include "G6PanelProtocol.h"

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAILED line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

// ---- Brightness range (G6PanelProtocol.h) ----
static void test_range() {
  CHECK(G6::range_max == 6);
  for (int r = 0; r <= 255; ++r) CHECK(G6::range_valid((uint8_t)r) == (r <= 6));

  // Per-trial byte: 0 = stored, 1..7 = range 0..6, above = refused.
  CHECK(!G6::trial_range_param_overrides(0));
  for (int p = 0; p <= 255; ++p) CHECK(G6::trial_range_param_valid((uint8_t)p) == (p <= 7));
  for (int p = 1; p <= 7; ++p) {
    CHECK(G6::trial_range_param_overrides((uint8_t)p));
    CHECK(G6::trial_range_from_param((uint8_t)p) == p - 1);
    CHECK(G6::range_valid(G6::trial_range_from_param((uint8_t)p)));
  }

  // A frame of blocks: the last byte of each block is the range.
  for (uint16_t blk : { G6::block_byte_count_gs2, G6::block_byte_count_gs16 }) {
    uint8_t frame[3 * 203];
    std::memset(frame, 0xFF, sizeof(frame));               // pixel bytes of any value never count
    for (int p = 0; p < 3; ++p) frame[p * blk + blk - 1] = (uint8_t)(p * 3);   // ranges 0, 3, 6
    CHECK(G6::first_block_with_bad_range(frame, 3, blk) == -1);
    frame[1 * blk + blk - 1] = 7;                           // one above the largest
    CHECK(G6::first_block_with_bad_range(frame, 3, blk) == 1);
    frame[0 * blk + blk - 1] = 255;                         // an old duty byte
    CHECK(G6::first_block_with_bad_range(frame, 3, blk) == 0);
    CHECK(G6::first_block_with_bad_range(frame, 0, blk) == -1);
  }

  // The PSRAM index block carries the range as its last byte, with even parity over the block.
  uint8_t block[G6::block_byte_count_psram_range];
  CHECK(G6::build_psram_index_block(block, 0x1234, G6::cmd_disp_psram_range_oneshot, 5) == G6::block_byte_count_psram_range);
  CHECK(block[G6::block_byte_count_psram_range - 1] == 5);
  unsigned ones = 0;
  for (uint8_t b : block) ones += (unsigned)__builtin_popcount(b);
  CHECK((ones & 1u) == 0);

  // Trigger edge flags of panel command 0x07: bit 0 only.
  CHECK(G6::trig_edge_rising == 0x01);
  CHECK(G6::trig_edge_flags_mask == 0x01);
}

int main() {
  test_range();
  if (failures == 0) std::printf("ok\n");
  return failures ? 1 : 0;
}
