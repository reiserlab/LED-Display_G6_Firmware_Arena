#ifndef SCAN_LOGIC_H
#define SCAN_LOGIC_H
// The counted scan — pure math, no Arduino, so the host tests in
// test/test_scan_logic/ can check it. It is the only scan the panel has.
//
// Why counted: the light of a column pulse is not proportional to its width
// below about 500 ns (10-10 bench, 2026-12-20; bench/dim-scan-2026-12-20.md).
// A gray level is therefore made from the NUMBER of pulses, and every pulse of
// an LED type has the same width:
//
//   - Gray level: the row slot has 15 rounds. In each round the four LED
//     types (banks, bank_logic.h) get one unit pulse each. A pixel at gray
//     level g is lit in rounds 0..g-1, so it gets g pulses. (Gray_2: a lit
//     pixel gets all 15.) 15 x 4 = 60 planes per row. In scan mode 1 the
//     banks are interleaved, so two pulses of one LED are never back to back.
//   - Window table: ns a bank is lit per row at level 15 and range 0. The unit
//     pulse of a bank is a 15th of its window. One-shot, Persistent and Gated
//     frames use the standard table (0x05), Triggered frames the Triggered
//     table (0x07, or the standard table / 3 when none is set); both in
//     bank_store_logic.h. A bank with window 0 is dark.
//   - Range: the last byte of every display command (the byte that was the
//     duty cycle). Range r lights every pixel at 1 / 2^r of range 0:
//         0 = full, 1 = 1/2, 2 = 1/4, 3 = 1/8, 4 = 1/16, 5 = 1/32, 6 = 1/64
//     Any other value is DARK (never brighter than asked). The range changes
//     the unit pulse width, not the counts, so the 15 gray steps stay exact
//     inside every range. Each LED type loses a fixed time at the start of a
//     pulse (its dead time), so the unit pulse of range r is
//         on = dead + (window / 15 - dead) / 2^r,   nearest clock cycle,
//     never below the 2 cycles (13 ns) the column program needs. The dead
//     times belong to the panel's type (panel_types.h). One table
//     of four dead times serves all ranges (bench report, 5j and 5k: within
//     5 % per type down to 1/8; at 1/16 one clock cycle is up to 10 % of a
//     type's light). With short windows (a Triggered table) the unit is close
//     to the dead time and the higher ranges get coarse: two ranges can give
//     the same pulse.
//     Ranges 5 and 6 are the last steps and are NOT held to the 5 % (owner,
//     2026-12-20: "non-linear is OK"). On the v0.5 table the lit part of a
//     pulse (pulse - dead time) is 14 to 34 ns at range 5 and 8 to 14 ns at
//     range 6: one or two clock cycles, so the rounding alone puts a type up
//     to 12 % (range 5) or 18 % (range 6) off. Measured on the 10-10 arena,
//     2026-12-21 (bench report, 5v and 5y): with the standard tables the
//     summed light is within 6 % of the halving at range 5 and 6 to 11 % high
//     at range 6. KNOWN LIMIT (owner, 2026-12-21: documented, not fixed):
//     with the derived Triggered table (standard / 3) the pulses of ranges 5
//     and 6 are within three cycles of the dead times, the shortest within
//     one, and the light is 1.2 to 2.7 times the halving; range 6 is about
//     1/24 (v0.4 table 3200 4500 10200 29900) and 1/35 (v0.5) of range 0,
//     not 1/64. Within a few ns of its dead time an LED emits more
//     than this rule says. A range 7 is not offered: violet and blue would
//     have a quarter of a cycle past their dead times.
//     (Until 2026-12-21 the shortest pulse was 5 cycles, 33 ns. Ranges 0 to 5
//     of the two standard tables have the same pulses as before; short
//     Triggered tables get shorter pulses in their high ranges.)
//   - Scan mode: 1 = one LED type per column (four-color panels): each bank
//     plane lights its own columns. 0 = one LED type on the whole panel:
//     every bank plane lights all 20 columns, so an LED is lit for the sum
//     of the four windows. Its four pulses of a round are 3 cycles (20 ns)
//     apart, so they act as one longer pulse per round: NOT measured, and
//     the dead-time rule of the ranges is only approximate there.
//
// Light of a pixel = (light of one unit pulse) x gray level x rows lit per
// second (Persistent and Gated-while-HIGH: the scan rate, 1000 Hz; One-shot:
// the controller's frame rate; Triggered: trigger rate / 20). The counts are
// exact, so the light is proportional to each of them.
//
// ROW LENGTH: row_cycles() = 15 x (sum over the banks of: unit ON cycles + 3
// for a lit bank, 5 for a bank with window 0) + 10 cycles. With four lit
// banks that is the windows + 1.27 us, give or take the rounding of each unit
// to a cycle (0.2 us at most); every dark bank adds 0.5 us. The window
// tables the panel accepts (Bank::check_windows: 48 us in all) give rows of
// 49.77 us at most, inside the 50 us row slot of the 1 kHz scan (kMaxRowNs).
// (Until 2026-12-21 the column program took one cycle less per lit plane and
// two more per dark one: rows with four lit banks were 0.4 us shorter.)
// A row over that is DARK; no accepted table makes one (host test). A frame
// whose 20 rows, with the arm and poll between them, take more than 1 ms
// lengthens the Persistent scan period by the difference. For Triggered the
// host has to check the row, plus the trigger latency, against the rig's
// window and line period.

#include <stdint.h>
#include "bank_logic.h"

namespace Scan {

constexpr int kRounds         = 15;                      // one per gray step
constexpr int kPlanesPerRound = Bank::kNumBanks;         // one unit pulse per bank
constexpr int kPlanes         = kRounds * kPlanesPerRound;

constexpr int kSize = 20;                                // rows (and columns) of a panel

constexpr uint32_t kAllColumns = 0xFFFFFu;

// Ranges 0..kNumRanges-1; range r is 1 / 2^r of range 0.
constexpr uint8_t kNumRanges = 7;
inline bool range_valid(uint8_t range) { return range < kNumRanges; }

// Dead time per LED type: a column of the panel's type row (panel_types.h;
// v0.5 panels 39, 25, 26, 13 ns, 10-10 bench 2026-12-20, report 5j; v0.4
// panels 37, 23, 26, 20).

// Longest row the scan runs, in ns: the row slot of the 1 kHz scan (1 ms /
// 20 rows). Every table Bank::check_windows() accepts stays inside it.
constexpr uint32_t kMaxRowNs = 50000;

// Fixed cycles of the column program per plane, on top of its delay, and
// the margin the row is held past its columns (twopio_program.h,
// display_scan_twopio.cpp).
constexpr uint32_t kPlaneOverheadCycles = 5;
constexpr uint32_t kRowMarginCycles     = 10;

// The word the column program takes per plane: the delay in bits 0 to 11,
// the 20-bit column pattern above it.
constexpr unsigned kPlaneDelayBits = 12;
constexpr uint32_t kMaxPlaneDelay  = (1u << kPlaneDelayBits) - 1;
inline uint32_t plane_word(uint32_t columns, uint32_t delay) {
    return (columns << kPlaneDelayBits) | (delay & kMaxPlaneDelay);
}
inline uint32_t plane_columns(uint32_t word) { return word >> kPlaneDelayBits; }
inline uint32_t plane_delay(uint32_t word)   { return word & kMaxPlaneDelay; }

// ON time of a bank's unit pulse in clock cycles, for its window (ns per row
// at level 15, range 0), its dead time and a valid range. Window 0 stays 0
// (bank dark). A window so short that its unit is inside the dead time is
// not scaled (it emits next to nothing in every range).
inline uint32_t unit_on_cycles(uint32_t window_ns, uint32_t dead_ns, uint8_t range,
                               uint32_t cycles_per_us) {
    if (window_ns == 0) return 0;
    // In units of ns / 15, times 2^range: no rounding before the last step.
    uint64_t full = window_ns;                            // 15 x unit
    uint64_t dead = (uint64_t)dead_ns * kRounds;          // 15 x dead time
    uint64_t on   = (full > dead) ? (dead << range) + (full - dead) : (full << range);
    uint64_t den  = ((uint64_t)1000u * kRounds) << range;
    uint32_t c    = (uint32_t)((on * cycles_per_us + den / 2) / den);
    return (c < Bank::kOnOverheadCycles) ? Bank::kOnOverheadCycles : c;
}

// Plane index inside a row: round-major, then the four banks.
inline int plane_index(int round, int bank) { return round * kPlanesPerRound + bank; }

// Number of unit pulses for a pixel value. Gray_2 "on" is Gray_16 level 15.
inline int pulses_for(uint8_t pixel, bool gray2) {
    return gray2 ? ((pixel & 0x01) ? kRounds : 0) : (pixel & 0x0F);
}

inline bool lit_in_round(int pulses, int round) { return round < pulses; }

// The four unit pulses, as the column program takes them.
struct Units {
    uint32_t mask[Bank::kNumBanks];    // the columns the bank's plane lights, 0 if the bank is dark
    uint32_t delay[Bank::kNumBanks];   // PIO delay: ON cycles - 2
};

// Clock cycles one row takes: 15 rounds of four bank planes, each delay + 5
// cycles, plus the row's hold margin. This is the sum twopio_precompute()
// makes from the plane table.
inline uint32_t row_cycles(const Units &u) {
    uint32_t round = 0;
    for (int k = 0; k < Bank::kNumBanks; k++) round += u.delay[k] + kPlaneOverheadCycles;
    return (uint32_t)kRounds * round + kRowMarginCycles;
}

inline bool row_fits(const Units &u, uint32_t cycles_per_us) {
    return (uint64_t)row_cycles(u) * 1000u <= (uint64_t)kMaxRowNs * cycles_per_us;
}

// The units the scan uses for a window table, a dead-time table, a range and
// a scan mode (per_bank: true = each bank plane lights its own columns,
// false = every bank plane lights all columns). DARK (every bank masked,
// shortest planes) for a range that does not exist and for a table whose row
// is over the budget: never a longer row or a guessed width.
inline Units units_for(const uint16_t window_ns[Bank::kNumBanks],
                       const uint16_t dead_ns[Bank::kNumBanks],
                       bool per_bank, uint8_t range, uint32_t cycles_per_us) {
    if (!range_valid(range)) return Units{};
    Units u{};
    for (int k = 0; k < Bank::kNumBanks; k++) {
        uint32_t on = unit_on_cycles(window_ns[k], dead_ns[k], range, cycles_per_us);
        u.mask[k]  = on ? (per_bank ? Bank::kBankMask[k] : kAllColumns) : 0u;
        u.delay[k] = Bank::pio_delay(on);
        if (u.delay[k] > kMaxPlaneDelay) return Units{};   // does not fit the plane word
    }
    if (!row_fits(u, cycles_per_us)) return Units{};
    return u;
}

// Reference builder (the firmware uses plane_build.h, which the host tests
// compare with this one). Add one pixel (schematic column, pulse count) to
// its row's per-round column words: bit set in rounds 0..pulses-1.
inline void add_pixel(uint32_t round_words[kRounds], int sch_col, int pulses) {
    for (int j = 0; j < kRounds; j++) {
        if (lit_in_round(pulses, j)) round_words[j] |= (1UL << sch_col);
    }
}

// One row's kPlanes plane words from its per-round words.
inline void row_planes(const uint32_t round_words[kRounds], const Units &u,
                       uint32_t out[]) {
    for (int j = 0; j < kRounds; j++) {
        for (int k = 0; k < Bank::kNumBanks; k++) {
            out[plane_index(j, k)] = plane_word(round_words[j] & u.mask[k], u.delay[k]);
        }
    }
}

} // namespace Scan

#endif // SCAN_LOGIC_H
