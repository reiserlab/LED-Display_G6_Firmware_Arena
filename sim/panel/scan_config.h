#ifndef SCAN_CONFIG_H
#define SCAN_CONFIG_H
// LAB-286 — runtime scan configuration: the scan mode (one LED type on the
// whole panel, or one LED type per column: bank windows), the 4-entry window
// table (bank_logic.h) and the Triggered table.
//
// Core 0 (the USB bench console, or the v3 0x05 / 0x07 commands and the
// records they can store: bank_store.h) requests a config; core 1 picks it up
// in Display::update() and rebuilds the scan data before its next frame, so a
// frame never mixes two configs. A boot starts from the row of the panel's
// stored type (panel_types.h: scan mode, standard table, dead times) and then
// takes the panel's stored records, if it has any. The firmware cannot tell a
// four-color panel from a single-color one (same board, same pins): the
// stored type says it. Until the type is read, and on a panel without a known
// type, the scan is the neutral one (PanelType::kNeutral).
//
// Both modes run the counted scan (scan_logic.h) with the same window table:
// mode 1 lights each bank's columns in that bank's window; mode 0 lights all
// 20 columns in every window, so an LED is lit for the sum of the four.

#include <stdint.h>
#include "bank_logic.h"
#include "bank_store_logic.h"
#include "panel_types.h"
#include "scan_logic.h"

enum class ScanMode : uint8_t { OneType = 0, BankWindows = 1 };

// A ScanConfig starts as the scan of the build's default row: the neutral
// scan in every release build (PANEL_TYPE_DEFAULT 0), a type's row in the
// bench builds that set one.
struct ScanConfig {
    ScanMode mode = PanelType::scan_row(PanelType::default_row()).mode
                        ? ScanMode::BankWindows : ScanMode::OneType;
    // Standard table: ns a bank is lit per row at level 15 and range 0, in
    // One-shot, Persistent and Gated frames.
    uint16_t window_ns[Bank::kNumBanks] = {
        PanelType::scan_row(PanelType::default_row()).window_ns[0],
        PanelType::scan_row(PanelType::default_row()).window_ns[1],
        PanelType::scan_row(PanelType::default_row()).window_ns[2],
        PanelType::scan_row(PanelType::default_row()).window_ns[3]};
    // Dead time per LED type, ns (scan_logic.h): from the panel's type row
    // only. No command sets it.
    uint16_t dead_ns[Bank::kNumBanks] = {
        PanelType::scan_row(PanelType::default_row()).dead_ns[0],
        PanelType::scan_row(PanelType::default_row()).dead_ns[1],
        PanelType::scan_row(PanelType::default_row()).dead_ns[2],
        PanelType::scan_row(PanelType::default_row()).dead_ns[3]};
    // Triggered table (bank_store_logic.h): the same for Triggered frames.
    // Not set: the standard table / 3 (scan_trig_windows()).
    bool     trig_set = false;
    uint16_t trig_ns[Bank::kNumBanks] = {0, 0, 0, 0};
    // Trigger edge of a Triggered frame: false = falling (HIGH -> LOW), the
    // default; true = rising. Set with the Triggered table (0x07 flags).
    bool     trig_rising = false;
    // A known panel type backs this configuration (panel_types.h). False:
    // the neutral scan of a panel with no known type. Core 1 then keeps no
    // host content: it drops what it shows when the type is lost and
    // restores nothing after an error glyph (display.cpp). Not plane data.
    bool     typed = PanelType::default_row() != nullptr;
    // The code of that type (panel_types.h), 0 with no known type. It tells
    // one known type from another; not plane data either.
    uint16_t type_code = PanelType::default_row() ? PanelType::default_row()->code : 0;
};

// True when a change from `was` to `now` takes the panel's type away or
// gives it another one: the content on the display, and what an error glyph
// would restore, was sent for the old type and must go dark. A panel that
// gets its first type keeps what it shows (the face after an update).
inline bool scan_type_changed(const ScanConfig &was, const ScanConfig &now) {
    return was.typed && (!now.typed || now.type_code != was.type_code);
}

// The scan of a type row (nullptr: the neutral scan), with no stored record
// applied: no Triggered table set, falling edge.
inline ScanConfig scan_config_of(const PanelType::Row *row) {
    const PanelType::Row &r = PanelType::scan_row(row);
    ScanConfig s;
    s.mode = r.mode ? ScanMode::BankWindows : ScanMode::OneType;
    for (int k = 0; k < Bank::kNumBanks; k++) {
        s.window_ns[k] = r.window_ns[k];
        s.dead_ns[k]   = r.dead_ns[k];
    }
    s.trig_set    = false;
    s.trig_rising = false;
    for (int k = 0; k < Bank::kNumBanks; k++) s.trig_ns[k] = 0;
    s.typed       = (row != nullptr);
    s.type_code   = row ? row->code : 0;
    return s;
}

// A stored or sent scan record (0x05) replaces the mode and the standard
// table. The dead times stay the row's.
inline void scan_set_std(ScanConfig &s, const BankStore::Config &c) {
    s.mode = c.mode ? ScanMode::BankWindows : ScanMode::OneType;
    for (int k = 0; k < Bank::kNumBanks; k++) s.window_ns[k] = c.window_ns[k];
}

// A stored or sent Triggered record (0x07) sets the Triggered table and edge.
inline void scan_set_trig(ScanConfig &s, const uint16_t w[Bank::kNumBanks], uint8_t flags) {
    s.trig_set    = true;
    s.trig_rising = (flags & BankStore::kTrigRising) != 0;
    for (int k = 0; k < Bank::kNumBanks; k++) s.trig_ns[k] = w[k];
}

// What a boot gives a panel: the row of its type, then its stored records
// (nullptr: no such record). A panel with no known type (row nullptr) gets
// the neutral scan and nothing else: its stored records stay in the flash
// and apply once it has a type. They were made for LEDs this firmware cannot
// name, and the neutral scan is what keeps the error glyph safe and visible.
inline ScanConfig scan_config_boot(const PanelType::Row *row, const BankStore::Config *std_rec,
                                   const uint16_t *trig_rec, uint8_t trig_flags) {
    ScanConfig s = scan_config_of(row);
    if (!row) return s;
    if (std_rec) scan_set_std(s, *std_rec);
    if (trig_rec) scan_set_trig(s, trig_rec, trig_flags);
    return s;
}

// The Triggered windows the scan uses for `s`: its table, or the derived one.
inline void scan_trig_windows(const ScanConfig &s, uint16_t out[Bank::kNumBanks]) {
    if (s.trig_set) {
        for (int k = 0; k < Bank::kNumBanks; k++) out[k] = s.trig_ns[k];
    } else {
        BankStore::derive_trig(s.window_ns, BankStore::kTrigDerivedScale, out);
    }
}

// The trigger edge the scan uses for `s`: rising only with a table set (the
// derived table always goes with the falling edge).
inline bool scan_trig_rising(const ScanConfig &s) { return s.trig_set && s.trig_rising; }

// True if `a` and `b` give the same plane data for every frame: same scan
// mode, standard table, dead times and Triggered windows. The trigger edge
// is not plane data. (Display::update() skips the rebuild then.)
inline bool scan_same_planes(const ScanConfig &a, const ScanConfig &b) {
    if (a.mode != b.mode || a.trig_set != b.trig_set) return false;
    for (int k = 0; k < Bank::kNumBanks; k++) {
        if (a.window_ns[k] != b.window_ns[k]) return false;
        if (a.dead_ns[k] != b.dead_ns[k]) return false;
        if (a.trig_set && a.trig_ns[k] != b.trig_ns[k]) return false;
    }
    return true;
}

enum class ScanConfigResult : uint8_t { Ok, WindowTooLong, TotalTooLong, QueueFull };

// Core 0, from setup(): create the core 0 -> core 1 request queue.
void scan_config_init();

// Core 0: validate `cfg` and queue it for core 1. On anything but Ok nothing
// changes. The request is applied before core 1's next frame.
ScanConfigResult scan_config_request(const ScanConfig &cfg);

// Core 0: the last accepted request (what core 1 is running, or will be once
// scan_config_applied() turns true).
const ScanConfig &scan_config_requested();
bool scan_config_applied();

// Core 1: take the newest pending request, if any (drain-to-latest). Returns
// true if `out` was updated; that also marks the request applied, so call it
// only where the caller rebuilds the scan data right away.
bool scan_config_poll(ScanConfig &out);

#endif // SCAN_CONFIG_H
