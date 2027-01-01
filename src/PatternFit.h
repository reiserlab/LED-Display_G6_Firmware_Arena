#pragma once

#include <stddef.h>
#include <stdint.h>

// How a pattern file on the SD card fits the panels the controller drives
// (ArenaRows.h), and how one of its frames is read. Pure: no Arduino, no SD
// (compiled on the host by tests/host/stage1_host_test.cpp).
//
// A pattern file holds its frames row by row, panel row 1 first. A file with
// the controller's columns and MORE rows than the controller drives is played:
// the blocks of the first (driven rows x columns) panels of each frame are
// sent, the blocks of the other rows are read (the frame's CRC-16 covers
// them) and not sent. A file with fewer rows or other columns is refused.
// Feature bit 17 (constants.h) says the controller does this.
namespace PatternFit {

constexpr uint8_t kExact   = 0;  // the file's rows x columns are the driven ones
constexpr uint8_t kLarger  = 1;  // same columns, more rows: rows 1..driven are sent
constexpr uint8_t kRefused = 2;  // fewer rows, or other columns

inline uint8_t fit(uint8_t file_rows, uint8_t file_cols, uint8_t driven_rows, uint8_t cols) {
  if (file_cols != cols || file_rows < driven_rows || driven_rows == 0) return kRefused;
  return file_rows == driven_rows ? kExact : kLarger;
}

// One frame read. The body of a frame in the file is prefix + file_panels
// blocks; the caller's buffer needs prefix + sent_panels blocks. `first` bytes
// are read into the buffer in one read (the whole body when it fits, so a
// file of the build's own size costs one read as before), `rest` bytes are
// read past it in pieces; the CRC runs over first + rest.
struct FrameRead {
  uint32_t sent_body;  // bytes the caller sends from its buffer
  uint32_t file_body;  // bytes of the frame in the file, without the CRC trailer
  uint32_t first;      // read into the buffer
  uint32_t rest;       // read after that, not kept
  bool     ok;         // the buffer holds the sent part
};

inline FrameRead frameRead(uint16_t file_panels, uint16_t sent_panels, uint16_t block_bytes,
                           uint16_t prefix_bytes, size_t buffer_bytes) {
  FrameRead r;
  r.sent_body = (uint32_t)prefix_bytes + (uint32_t)sent_panels * block_bytes;
  r.file_body = (uint32_t)prefix_bytes + (uint32_t)file_panels * block_bytes;
  r.ok        = sent_panels > 0 && sent_panels <= file_panels && buffer_bytes >= r.sent_body;
  r.first     = r.file_body <= buffer_bytes ? r.file_body : (uint32_t)buffer_bytes;
  r.rest      = r.file_body - r.first;
  return r;
}

}  // namespace PatternFit
