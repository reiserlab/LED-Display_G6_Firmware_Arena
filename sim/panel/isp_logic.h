#ifndef ISP_LOGIC_H
#define ISP_LOGIC_H

#include <stdint.h>

#include "protocol.h"  // CMD_ID_* opcodes, PANEL_SIZE

// Arduino-free ISP logic: staging-protocol constants, the WRITE_PAGE bounds
// check, visual-indicator geometry (LAB-44), and the boot-indicator retire
// filter. Shared between the firmware (isp.cpp / messenger.cpp) and the
// host-side unit tests (test/test_isp_logic/), so this header must stay free
// of Arduino, pico-sdk, and Eigen includes.

namespace Isp {

// --- Staging protocol constants (MUST match the controller's IspController) --
constexpr uint32_t kStageMax    = 2u * 1024u * 1024u;  // <= RP2354 2 MiB app flash
constexpr uint16_t kPageBytes   = 256;                 // flash program granule (WRITE_PAGE)
constexpr uint32_t kSectorBytes = 4096;                // flash erase granule (reported in ENTER reply)

// WRITE_PAGE bounds check on the 24-bit page index. Checked on the index
// itself (not on idx * kPageBytes) so a huge index cannot wrap the 32-bit
// offset math and slip past the staging limit.
constexpr uint32_t kMaxPages = kStageMax / kPageBytes;
inline bool write_page_in_bounds(uint32_t idx) { return idx < kMaxPages; }

// --- Visual programming indicator (LAB-44) ----------------------------------
// One 20-column bar (central 10 rows, 5..14) spans the whole visible update
// process, weighted roughly by wall-clock: WRITE_PAGE upload fills columns
// 0..kUploadCols, VERIFY_STAGED entry lights kVerifyEntryCols, and COMMIT's
// LittleFS staging animates kVerifyEntryCols..PANEL_SIZE (full bar = staged,
// reboot imminent). The post-reboot OTA-copy window is necessarily dark (the
// OTA stub runs before the framework); the boot smiley signals completion.
//
// The panel does not know the image total up front (only the controller
// does), so the upload segment is scaled to a nominal image size; a larger
// image wraps and refills within the segment, an indeterminate fallback for
// free. Real images (~96-140 KB -> ~380..550 pages) stay below nominal, so
// they fill near-linearly and never wrap.
constexpr uint32_t kNominalPages   = 576;  // ~144 KiB nominal image
constexpr int      kBarRowFirst    = 5;
constexpr int      kBarRowLast     = 14;
constexpr uint8_t  kIndicatorRange = 1;      // half of full (scan_logic.h)
constexpr uint8_t  kUploadCols     = 16;   // upload segment fills 0..16
constexpr uint8_t  kVerifyEntryCols = 17;  // lit columns at VERIFY_STAGED entry

// Upload-segment fill (0..kUploadCols) for `pages` staged pages.
inline uint8_t progress_cols(uint32_t pages) {
  uint32_t filled = pages * kUploadCols / kNominalPages;
  return (filled <= kUploadCols) ? (uint8_t)filled
                                 : (uint8_t)(filled % kUploadCols);
}

// Commit-staging fill (kVerifyEntryCols..PANEL_SIZE) for `written` of `total`
// bytes dumped to LittleFS. total == 0 cannot reach here (COMMIT rejects
// len == 0 upstream) but returns full as a safe degenerate. 32-bit safe:
// written * (PANEL_SIZE - kVerifyEntryCols) <= kStageMax * 3 < 2^32.
inline uint8_t commit_progress_cols(uint32_t written, uint32_t total) {
  if (total == 0 || written >= total) return PANEL_SIZE;
  return (uint8_t)(kVerifyEntryCols +
                   written * (uint32_t)(PANEL_SIZE - kVerifyEntryCols) / total);
}

// First content command retires the ISP boot-indicator flag (the post-flash
// smiley). COMM_CHECK, the error-glyph test command, the diagnostics query,
// the debug single-LED hold, the scan-configuration and panel-info set / get commands and
// the ISP opcodes are not content, so they do not count. (The hold must not:
// retiring the flag is flash work, which parks the scan core, and that core
// is what ends the hold on time.)
inline bool retires_boot_indicator(uint8_t cmd_id) {
  return cmd_id != CMD_ID_COMMS_CHECK &&
         cmd_id != CMD_ID_HOLD_SINGLE_LED &&
         cmd_id != CMD_ID_ERROR_DISPLAY &&
         cmd_id != CMD_ID_QUERY_DIAGNOSTIC &&
         cmd_id != CMD_ID_SET_BANK_WINDOWS &&
         cmd_id != CMD_ID_GET_BANK_WINDOWS &&
         cmd_id != CMD_ID_SET_TRIG_WINDOWS &&
         cmd_id != CMD_ID_SET_PANEL_INFO &&
         !(cmd_id >= CMD_ID_ISP_ENTER && cmd_id <= CMD_ID_ISP_EXIT_REBOOT);
}

// --- Indicator hand-over to the scan core ----------------------------------
// Bench, 2026-12-20: 6 of 11 program attempts on panels running a fast-path
// image failed, every one on a page whose handler pushes a bar frame. The
// controller reads a page receipt once, 500 us after the page, and the push
// sat between arming the receipt and parking to drive it. Why the fast path
// makes that late is inferred, not measured (the scan core now takes a queued
// frame at once and rebuilds it while the SPI core is still on its way).
//
// So in those builds the SPI core only posts a request word and the scan core
// makes the frame, kIndicatorDelayUs after it FIRST SAW the request. That is
// not a bound: a scan or a trigger wait can delay the first look by about a
// millisecond. Rules:
//   - request = (session generation << 8) | code; code is a bar of 0 to 20
//     columns or a face. ISP_ENTER raises the generation, so the first bar of
//     a session is a new request whatever the last one was. ENTER posts
//     nothing itself, so a boot smiley still waiting is not lost to it;
//   - only the latest request is drawn;
//   - a frame taken from the display queue (host content) withdraws the
//     request that was posted BEFORE the scan core looked at the queue: newer
//     content is never replaced by an older indicator, and a request posted
//     after that look is kept. Not told apart: a host frame queued and an
//     indicator posted after it, both before the look. The indicator is then
//     dropped (in practice the empty bar of page 0 after an all-off).
constexpr uint8_t  kIndNone          = 0xFF;  // nothing to draw (new session)
constexpr uint8_t  kIndSad           = 0xFE;  // kSadSmiley
constexpr uint8_t  kIndSmiley        = 0xFD;  // kSmiley
constexpr uint32_t kIndicatorDelayUs = 600;

constexpr uint16_t indicator_request(uint8_t generation, uint8_t code) {
  return (uint16_t)(((uint16_t)generation << 8) | code);
}
constexpr uint8_t indicator_code(uint16_t req) { return (uint8_t)(req & 0xFF); }

struct IndicatorLatch {
  uint16_t shown   = indicator_request(0, kIndNone);  // last drawn, or taken without drawing
  uint16_t seen    = indicator_request(0, kIndNone);  // request being waited on
  uint32_t seen_us = 0;                               // when it was first seen
};

// Scan core: true when the frame for `req` is to be drawn now. A "none"
// request is taken without drawing.
inline bool indicator_due(IndicatorLatch &s, uint16_t req, uint32_t now_us) {
  if (req == s.shown) { s.seen = req; return false; }
  if (indicator_code(req) == kIndNone) { s.shown = req; s.seen = req; return false; }
  if (req != s.seen) { s.seen = req; s.seen_us = now_us; return false; }
  if ((uint32_t)(now_us - s.seen_us) < kIndicatorDelayUs) return false;
  s.shown = req;
  return true;
}

// Scan core: other content has taken the display; drop the request `req`
// (the one read before the queue was looked at). A later request differs
// from it and starts its own wait.
inline void indicator_withdraw(IndicatorLatch &s, uint16_t req) {
  s.shown = req;
  s.seen  = req;
}

// --- Indicator glyphs --------------------------------------------------------
// Row 0 = top (same Pattern orientation the predef glyphs use); '#' = lit.

// Shown by boot_indicator_check() on the first boot after an ISP flash.
// constexpr, not inline: works pre-C++17, and each referencing TU owning its
// own internal-linkage copy is fine (only isp.cpp and the tests use these).
constexpr const char *kSmiley[PANEL_SIZE] = {
    "....................",
    "....................",
    "....................",
    "....................",
    ".....##......##.....",
    ".....##......##.....",
    "....................",
    "....................",
    "....................",
    "....................",
    "...#............#...",
    "....#..........#....",
    ".....#........#.....",
    "......########......",
    "....................",
    "....................",
    "....................",
    "....................",
    "....................",
    "....................",
};

// Shown when ISP_COMMIT fails to stage the image (status 8): a sad smiley,
// the mirror of the success face, so a failed panel is as obvious at a
// glance as a successful one.
constexpr const char *kSadSmiley[PANEL_SIZE] = {
    "....................",
    "....................",
    "....................",
    "....#.#......#.#....",
    ".....#........#.....",
    "....#.#......#.#....",
    "....................",
    "....................",
    "....................",
    "....................",
    "......########......",
    ".....#........#.....",
    "....#..........#....",
    "...#............#...",
    "....................",
    "....................",
    "....................",
    "....................",
    "....................",
    "....................",
};

}  // namespace Isp

#endif
