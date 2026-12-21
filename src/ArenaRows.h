#pragma once

#include <Arduino.h>
#include "constants.h"

// Active panel rows: how many of this build's panel rows the controller
// drives. One firmware build serves an arena populated with fewer rows than
// the board has positions for (for example 3 of 4 rows on arena_10-14).
//
// The setting is the single source of truth for geometry at run time:
//   * frames (stream 0x32, SD patterns, PSRAM, all-on, dark, error glyph)
//     carry rows() x cols panel blocks, row-major, so an N-row frame is the
//     first N rows of the full frame;
//   * SpiManager::transferFrame() sends only those rows, and
//     transferSinglePanel() refuses a panel beyond them: the controller never
//     addresses a row above the setting;
//   * an SD pattern must declare the build's columns and rows() rows or more:
//     of a file with more rows, rows 1..rows() are sent and the others are
//     skipped (PatternFit.h); fewer rows or other columns are refused
//     (CE_ARENA_MISMATCH);
//   * GET_FIRMWARE_VERSION (0xCB) reports rows() as its row count.
// The chip selects of the unused rows stay driven HIGH (SpiManager::begin):
// on arena_10-10 / 10-14 the four chip selects of a column gate the return
// data buffer, so none may float.
//
// Stored in the Teensy's EEPROM (survives power cycles and firmware uploads;
// it belongs to the controller, not to the SD card), as two copies written
// one after the other: a reset in the middle of a write leaves one copy
// intact, so the controller boots with either the old or the new value, never
// with a different one. No record means "all rows of this build", which is
// what every controller did before this setting existed. A firmware without
// this setting ignores the record. Host commands: GET_ACTIVE_ROWS 0xD2,
// SET_ACTIVE_ROWS 0xD3 (CommandProcessor).
namespace ArenaRows {

constexpr uint8_t kMaxRows = AC::constants::panel_count_per_frame_row;
constexpr uint8_t kCols    = AC::constants::panel_count_per_frame_col;

// Where the value in force came from (GET_ACTIVE_ROWS byte 3).
constexpr uint8_t kSourceDefault = 0;  // no valid record: all rows of the build
constexpr uint8_t kSourceStored  = 1;  // read from / written to the EEPROM record
constexpr uint8_t kSourceDamaged = 2;  // a record was there but neither copy checks out: all rows of the build

// Written only by begin(), store() and clear(); read through the accessors.
extern uint8_t rows_;     // 1..kMaxRows
extern uint8_t panels_;   // rows_ * kCols
extern uint8_t source_;

// Load the stored setting. Call once, early in setup(), before anything
// builds or sends a frame.
void begin();

inline uint8_t rows()   { return rows_; }
inline uint8_t panels() { return panels_; }
inline uint8_t source() { return source_; }

// Store and apply a new row count (1..kMaxRows). Returns nullptr on success,
// else a short error text; on failure the value in force is unchanged. Writes
// the EEPROM only when the record differs, and reads it back. An EEPROM write
// can block for milliseconds: call with the display stopped.
const char *store(uint8_t rows);

// Erase the stored setting and go back to all rows of the build (source =
// default). Same return convention and the same display-stopped rule.
const char *clear();

}  // namespace ArenaRows
