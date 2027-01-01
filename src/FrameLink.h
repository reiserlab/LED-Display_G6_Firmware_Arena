#pragma once
#include <stdint.h>
#include <stddef.h>
#include "Crc.h"

// The frame of the host link, both directions (README.md, "Host link").
//
//   F5 | N u16 LE | request u8 | opcode u8 | body, N - 1 bytes | CRC-16 u16 LE
//
// The CRC-16 (CCITT-FALSE, Crc.h) covers everything between the marker and
// itself. A command's body is its arguments; a reply's is one status byte,
// then the payload. Request number 0 marks a frame the controller sends
// unasked: byte 4 is then a kind, not an opcode, and there is no status byte.
//
// On the wire every byte behind the marker is escaped: F5 as F6 01, F6 as
// F6 02. So an F5 there is always the start of a frame. N and the CRC-16 are
// counted before the escaping, and the buffers here hold frames without it.
//
// Pure C++ with no Arduino in it: tests/host/ runs it on the computer.
namespace FrameLink {

constexpr uint8_t kMarker        = 0xF5;
constexpr uint8_t kEscape        = 0xF6;
constexpr size_t  kOverhead      = 6;     // marker, N, request, CRC-16: a frame is N + 6 bytes before the escaping
constexpr size_t  kBodyAt        = 5;     // offset of the body in a frame
constexpr uint8_t kKindDebugText = 0x01;  // unasked frame: one line of text, no newline

// Fill in the frame around a body that is already at out + kBodyAt.
// Returns the frame's length in bytes, before the escaping.
inline size_t seal(uint8_t *out, uint8_t request, uint8_t opcode, size_t body_len) {
  const uint16_t n = (uint16_t)(1 + body_len);
  out[0] = kMarker;
  out[1] = (uint8_t)n;
  out[2] = (uint8_t)(n >> 8);
  out[3] = request;
  out[4] = opcode;
  const uint16_t crc = G6::crc16_ccitt_false(out + 1, 3 + (size_t)n);
  out[4 + n] = (uint8_t)crc;
  out[5 + n] = (uint8_t)(crc >> 8);
  return n + kOverhead;
}

// The wire bytes of frame[at...len), as many as fit in out[0...cap). Moves
// `at` on, never into the middle of an escaped byte. Returns the bytes put out.
inline size_t escape(const uint8_t *frame, size_t len, size_t &at, uint8_t *out, size_t cap) {
  size_t n = 0;
  for (; at < len && n < cap; ++at) {
    const uint8_t b = frame[at];
    if (at == 0 || (b != kMarker && b != kEscape)) { out[n++] = b; continue; }
    if (cap - n < 2) break;
    out[n++] = kEscape;
    out[n++] = (uint8_t)(b - kMarker + 1);
  }
  return n;
}

struct Counters {
  uint32_t bad        = 0;   // frames with a wrong check sum, length or escape
  uint32_t unfinished = 0;   // frames ended by the marker of the next one
  uint32_t dropped    = 0;   // bytes, as received, that were in no good frame
};

// Finds the frames in the received bytes. A marker starts a frame, whatever
// came before it. A frame that fails is dropped whole; nothing inside it is
// looked at again. No time is counted: an unfinished frame waits for its rest
// or for the next marker.
class Parser {
 public:
  // n_max: the largest N accepted. buf holds n_max + kOverhead bytes.
  Parser(uint8_t *buf, uint16_t n_max) : buf_(buf), n_max_(n_max) {}

  // Take received bytes until a good frame is whole. Returns how many were
  // taken. Takes none while ready().
  size_t feed(const uint8_t *p, size_t n) {
    size_t i = 0;
    while (i < n && !ready_) {
      uint8_t b = p[i++];
      ++raw_;
      if (b == kMarker) {
        if (len_ > 0) ++counters.unfinished;
        counters.dropped += raw_ - 1;
        raw_     = 1;
        buf_[0]  = kMarker;
        len_     = 1;
        end_     = 0;
        escaped_ = false;
        continue;
      }
      if (len_ == 0) continue;                           // outside a frame
      if (escaped_) {
        escaped_ = false;
        if (b != 1 && b != 2) { fail(); continue; }
        b = (uint8_t)(kMarker + b - 1);
      } else if (b == kEscape) {
        escaped_ = true;
        continue;
      }
      buf_[len_++] = b;
      if (len_ == 3) {
        const uint16_t frame_n = (uint16_t)(buf_[1] | (buf_[2] << 8));
        if (frame_n == 0 || frame_n > n_max_) { fail(); continue; }
        end_ = frame_n + kOverhead;
      } else if (len_ == end_) {
        if (G6::crc16_ccitt_false(buf_ + 1, len_ - 3) != (uint16_t)(buf_[len_ - 2] | (buf_[len_ - 1] << 8))) { fail(); continue; }
        ready_ = true;
      }
    }
    if (len_ == 0) { counters.dropped += raw_; raw_ = 0; }
    return i;
  }

  // A good frame lies in the buffer, until release().
  bool     ready() const   { return ready_; }
  uint8_t  request() const { return buf_[3]; }
  uint8_t  opcode() const  { return buf_[4]; }
  uint8_t *body() const    { return buf_ + kBodyAt; }
  uint16_t bodyLen() const { return (uint16_t)(end_ - kOverhead - 1); }
  void     release()       { ready_ = false; len_ = 0; raw_ = 0; }

  Counters counters;

 private:
  uint8_t *buf_;
  uint16_t n_max_;
  size_t   len_     = 0;       // bytes of the frame in buf_, without escapes; 0 = outside a frame
  size_t   end_     = 0;       // its whole length, once N is there
  uint32_t raw_     = 0;       // bytes received for it, escapes included
  bool     escaped_ = false;   // the byte before was kEscape
  bool     ready_   = false;

  void fail() { ++counters.bad; len_ = 0; }
};

}  // namespace FrameLink
