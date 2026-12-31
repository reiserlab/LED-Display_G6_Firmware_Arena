#pragma once
#include <Arduino.h>
#include <stdarg.h>
#include "constants.h"
#include "FrameLink.h"

// Debug text (DEBUG_SERIAL builds). It shares the USB port with the replies,
// so each line is a frame of its own: request number 0, kind kKindDebugText
// (FrameLink.h). Nothing here ever waits: a line that the USB buffers cannot
// take whole is dropped.
#ifdef DEBUG_SERIAL
inline void debugTextFrame(uint8_t *frame, size_t text_len) {
  while (text_len > 0 && (frame[FrameLink::kBodyAt + text_len - 1] == '\n' ||
                          frame[FrameLink::kBodyAt + text_len - 1] == '\r')) --text_len;
  const size_t n = FrameLink::seal(frame, 0, FrameLink::kKindDebugText, text_len);
  if (Serial.availableForWrite() >= (int)n) Serial.write(frame, n);
}

// DebugLines: the Print of the start-up report and of the panel tables, one
// frame per line. Unlike DBG_PRINTF it does not look at g_dbg_on, which only a
// host command sets (SET_DIAG_OUTPUT, 0xC3): the start-up report comes before
// any host can have sent one.
class DebugLines : public Print {
 public:
  size_t write(uint8_t c) override {
    if (c == '\n' || len_ == AC::constants::debug_text_byte_count_max) flushLine();
    if (c != '\n') frame_[FrameLink::kBodyAt + len_++] = c;
    return 1;
  }
  size_t write(const uint8_t *buffer, size_t size) override {
    for (size_t i = 0; i < size; ++i) write(buffer[i]);
    return size;
  }
  ~DebugLines() { if (len_ > 0) flushLine(); }

 private:
  uint8_t frame_[1 + AC::constants::debug_text_byte_count_max + FrameLink::kOverhead];   // 1: the kind
  size_t  len_ = 0;
  void flushLine() { debugTextFrame(frame_, len_); len_ = 0; }
};
#endif
