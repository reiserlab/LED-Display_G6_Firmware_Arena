#ifndef BANK_LOGIC_H
#define BANK_LOGIC_H
// LAB-286 — LED banks and the bank-window table: pure math (no Arduino, no
// hardware), so the host unit tests in test/test_bank_logic/ can check it.
//
// Four-color panels wire one LED type (bank) per electrical column:
// bank = sch_col % 4 (v0.4: T0 violet, T1 blue, T2 green, T3 yellow-orange;
// v0.5: violet, blue, yellow, orange-red), 20 LEDs per column, 5 LEDs of each
// bank per row. (The host's 2x2 lattice, 2*(lr%2) + (lc%2), is the same bank
// seen through layout.cpp's map.)
//
// The scan (scan_logic.h) lights one bank at a time inside each row slot, so
// at most 5 LEDs share the row driver at once. The window table gives, per
// bank, the ns it is lit per row at gray level 15 and range 0.

#include <stdint.h>

namespace Bank {

constexpr int kNumBanks = 4;

// Column-word masks: bank k = schematic columns c with c % 4 == k (bit c of
// the 20-bit column word drives COL_PIN[c] = GPc).
constexpr uint32_t kBankMask[kNumBanks] = {0x11111u, 0x22222u, 0x44444u, 0x88888u};

// Option B window lengths (ns per row at level 15, range 0): violet, blue,
// green, yellow-orange (v0.4). Chosen from the 2026-10-06 arena bench so
// violet, blue and green emit equal photons and yellow about half. Sum
// 44.9 µs.
// BANK_WINDOWS_NS overrides the table at build time for a panel set with other
// LEDs, e.g. -DBANK_WINDOWS_NS=7700,9900,16100,11300 (bench builds).
#ifndef BANK_WINDOWS_NS
#define BANK_WINDOWS_NS 4200, 5500, 12700, 22500
#endif
constexpr uint16_t kDefaultWindowNs[kNumBanks] = {BANK_WINDOWS_NS};

// Table limits. One window may take 45 µs; the four together may not exceed
// 48 µs, so the row the scan makes from the table (scan_logic.h: 15 unit
// pulses per bank plus 1.3 to 2 µs of overhead) stays inside the 50 µs row
// slot of the 1 kHz scan.
constexpr uint32_t kMaxWindowNs = 45000;
constexpr uint32_t kMaxTotalNs  = 48000;

// Column-program ON overhead: a plane with PIO delay x lights its columns for
// x + 2 cycles, so 2 cycles (13 ns) is the shortest pulse a plane can make
// (twopio_program.h; 5 cycles, 33 ns, until 2026-12-21). What the LED does
// with a pulse that short is another matter: its dead time is 13 to 39 ns.
constexpr uint32_t kOnOverheadCycles = 2;

enum class WindowCheck : uint8_t { Ok, WindowTooLong, TotalTooLong };

inline uint32_t window_total_ns(const uint16_t w[kNumBanks]) {
    uint32_t sum = 0;
    for (int k = 0; k < kNumBanks; k++) sum += w[k];
    return sum;
}

inline WindowCheck check_windows(const uint16_t w[kNumBanks]) {
    for (int k = 0; k < kNumBanks; k++) {
        if (w[k] > kMaxWindowNs) return WindowCheck::WindowTooLong;
    }
    if (window_total_ns(w) > kMaxTotalNs) return WindowCheck::TotalTooLong;
    return WindowCheck::Ok;
}

// Triggered table (bank_store_logic.h): the same limits. They are what the
// scan is proven to drive, not what a rig allows: a Triggered row must end
// inside the scanner's turnaround gap and before the next trigger edge (an
// edge that falls while a row is still lit is not seen, so that row slot is
// skipped). The firmware does not know a rig's gap or line rate; the host
// must check the sum of the table against them.
inline WindowCheck check_trig_windows(const uint16_t w[kNumBanks]) {
    return check_windows(w);
}

// PIO delay word for a requested ON time. Below the 2-cycle overhead the
// plane still lights for 2 cycles.
inline uint32_t pio_delay(uint32_t on_cycles) {
    return (on_cycles > kOnOverheadCycles) ? (on_cycles - kOnOverheadCycles) : 0u;
}

} // namespace Bank

#endif // BANK_LOGIC_H
