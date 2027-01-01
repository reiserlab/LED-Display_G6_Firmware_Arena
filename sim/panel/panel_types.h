#ifndef PANEL_TYPES_H
#define PANEL_TYPES_H
// Panel types: the one table that tells the firmware which LEDs a panel
// carries. Pure data and logic (no Arduino), shared by the firmware and the
// host tests in test/test_panel_types/.
//
// One firmware image serves every supported panel. What differs between
// panels (the scan mode, the standard window table and the dead times of the
// LED types) is a row of kRows, and the panel's stored label says which row:
// the type code of the panel-info record (SET_PANEL_INFO 0x08,
// bank_store_logic.h). A new panel type is a new row and a minor release,
// not a new image.
//
// TYPE CODES (decimal): LED family x 100 + hardware version in tenths.
//   103  single-color, panel v0.3     one LED type on the whole panel
//   204  four-color, panel v0.4       violet, blue, green, yellow-orange
//   205  four-color, panel v0.5       violet, blue, yellow, orange-red
//   900  development                  an LED set with no row yet (below)
// Reserved, no row in this firmware: 304 red + IR, panel v0.4.
// The firmware matches whole codes only; the arithmetic is for people.
//
// ORDER AT BOOT (bank_store.cpp): the row of the stored type; then a stored
// scan record (0x05) replaces the scan mode and the standard table; then a
// stored Triggered record (0x07) replaces the Triggered table and the edge.
// The dead times come from the row only. Erasing the 0x05 record returns to
// the row.
//
// A PANEL WITH NO KNOWN TYPE (no label stored, or a code that has no row in
// this firmware) shows no frame: a display command that would light a pixel
// gets the PE06 glyph (messenger.cpp), again for as long as such frames
// come; a frame that is dark anyway (all-off, or a range that does not
// exist) is accepted. What such a panel does draw (PE06 and the other
// glyphs, the update bar, the smiley after an update) uses kNeutral, which is
// safe on every panel: one LED type per column, so at most 5 LEDs of a row
// conduct at a time, and four equal windows, so a single-color panel shows
// no stripes. Its stored 0x05 / 0x07 records are not applied and it refuses
// new tables (bank_store.cpp): the neutral scan is all it runs. The records
// stay in the flash and apply when the panel gets a type.
//
// 900, development: the neutral scan for frames too. For a panel whose LEDs
// have no row yet: set its tables with 0x05 / 0x07 and measure. Its dead
// times are 0, so a range divides the whole unit pulse (at range 0 the dead
// times do not enter the pulse width at all: scan_logic.h).

#include <stddef.h>
#include <stdint.h>

#include "bank_logic.h"

namespace PanelType {

struct Row {
  uint16_t code;
  uint8_t  mode;                          // 0 one LED type on the whole panel, 1 one per column
  uint16_t window_ns[Bank::kNumBanks];    // standard table, ns per row at level 15, range 0
  uint16_t dead_ns[Bank::kNumBanks];      // time an LED type loses at the start of a pulse, ns
};

constexpr uint16_t kNone           = 0;     // what a panel with no label reports
constexpr uint16_t kSingleColorV03 = 103;
constexpr uint16_t kFourColorV04   = 204;
constexpr uint16_t kFourColorV05   = 205;
constexpr uint16_t kDevelopment    = 900;

// The neutral window: four of them make a 32 us row sum.
constexpr uint16_t kNeutralWindowNs = 8000;

constexpr Row kNeutral = {kNone, 1,
                          {kNeutralWindowNs, kNeutralWindowNs, kNeutralWindowNs, kNeutralWindowNs},
                          {0, 0, 0, 0}};

constexpr Row kRows[] = {
    // Single-color: every window lights all 20 columns, so an LED is lit for
    // the sum of the four (44.9 us). What the release build did until this
    // table existed. Gray levels and ranges are NOT measured in this mode;
    // the dead times are the four-color v0.5 numbers, unverified here.
    {kSingleColorV03, 0, {4200, 5500, 12700, 22500}, {39, 25, 26, 13}},
    // Four-color v0.4 (bench build bankon-v04-floor2, 2026-12-21).
    {kFourColorV04, 1, {3200, 4500, 10200, 29900}, {37, 23, 26, 20}},
    // Four-color v0.5 (bench build bankon-v05-floor2, 2026-12-21).
    {kFourColorV05, 1, {7700, 9900, 16100, 11300}, {39, 25, 26, 13}},
    {kDevelopment, 1,
     {kNeutralWindowNs, kNeutralWindowNs, kNeutralWindowNs, kNeutralWindowNs},
     {0, 0, 0, 0}},
};
constexpr size_t kNumRows = sizeof(kRows) / sizeof(kRows[0]);

// The row of a type code, or nullptr if this firmware has none.
constexpr const Row *find(uint16_t code) {
  for (size_t i = 0; i < kNumRows; i++) {
    if (kRows[i].code == code) return &kRows[i];
  }
  return nullptr;
}

// The type a build uses for a panel with NO label stored. 0 (every release
// build): none, the panel shows PE06 until it is labeled. Bench and self-test
// builds that run a lone panel without a controller set a code here
// (platformio.ini); tools/build_release.py refuses it in a release build.
#ifndef PANEL_TYPE_DEFAULT
#define PANEL_TYPE_DEFAULT 0
#endif
// A default type needs the bench mark next to it, so a flag that reaches the
// release env by another way (PLATFORMIO_BUILD_FLAGS) does not build.
#if PANEL_TYPE_DEFAULT != 0 && !defined(PANEL_BENCH_BUILD)
#error "PANEL_TYPE_DEFAULT is for bench builds only (they define PANEL_BENCH_BUILD). A release image must not carry a default panel type."
#endif
constexpr const Row *default_row() { return find(PANEL_TYPE_DEFAULT); }

// The row the scan uses for `row`: itself, or the neutral one.
constexpr const Row &scan_row(const Row *row) { return row ? *row : kNeutral; }

}  // namespace PanelType

#endif  // PANEL_TYPES_H
