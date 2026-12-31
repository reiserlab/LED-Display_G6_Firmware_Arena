#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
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
// Pure C++ with no Arduino in it: tests/host/ runs it on the computer.
namespace FrameLink {

constexpr uint8_t  kMarker        = 0xF5;
constexpr size_t   kOverhead      = 6;     // marker, N, request, CRC-16: a frame is N + 6 bytes
constexpr size_t   kBodyAt        = 5;     // offset of the body in a frame
constexpr uint8_t  kKindDebugText = 0x01;  // unasked frame: one line of text, no newline
constexpr uint32_t kGiveUpMs      = 250;   // a frame still incomplete this long after its marker was read is dropped
constexpr uint32_t kPassMaxMs     = 20;    // one main-loop pass counts at most this much toward kGiveUpMs
constexpr size_t   kPassSumMax    = 32768; // no new check sum in a pass that has summed this many bytes: false starts
                                           // made for it would cost 11 MB, about 0.2 s, in one pass

// Fill in the frame around a body that is already at out + kBodyAt.
// Returns the frame's length in bytes.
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

struct Frame {
  uint8_t  request;
  uint8_t  opcode;
  uint8_t *at;        // the frame's first byte, in the parser's buffer, until release()
  uint16_t body_len;
};

struct Counters {
  uint32_t bad_crc  = 0;   // a start whose check sum did not fit
  uint32_t gave_up  = 0;   // a frame in front that stayed incomplete
  uint32_t dropped  = 0;   // bytes outside frames
};

// Finds frames in the received bytes. One pass of the main loop is
//   pass(now); read up to room() bytes to tail(); added(n); next(f)
// and, when next() gave a frame, release() once its command has run. Nothing
// may be read between next() and release(): the frame lies in the buffer.
//
// A start that turns out to be no frame loses its marker byte only, and the
// search goes on behind that byte: the bytes a cut-off frame claims are looked
// at again, so a whole frame among them is found.
//
// Each start has kGiveUpMs of its own, from the pass that read its marker.
//
// The last byte of a check sum can be the marker's value. When a frame is cut
// just before that byte, the marker of the next frame completes it. So behind
// a frame that ends in the marker's value, that byte is looked at once more as
// a start, unless a marker follows: the next frame (a Stop) is found as well.
class Parser {
 public:
  // n_max: the largest N accepted. The buffer holds cap + 1 bytes, cap >= n_max + kOverhead.
  Parser(uint8_t *buf, size_t cap, uint16_t n_max) : buf_(buf), cap_(cap), n_max_(n_max) {}

  // Start of a pass. The time a frame has been incomplete is counted in
  // passes of at most kPassMaxMs: when the main loop was held up, the rest of
  // the frame may be waiting in the USB buffers, and it is not the host that
  // is late.
  void pass(uint32_t now_ms) {
    const uint32_t dt = now_ms - last_pass_ms_;
    last_pass_ms_ = now_ms;
    clock_ms_ += dt < kPassMaxMs ? dt : kPassMaxMs;
    summed_ = 0;
    if (pos_ > 0) {
      len_ -= pos_;
      if (len_ > 0) memmove(buf_, buf_ + pos_, len_);
      size_t kept = 0;
      for (size_t i = 0; i < reads_; ++i)
        if (read_[i].end > pos_) read_[kept++] = Read{read_[i].end - pos_, read_[i].at_ms};
      reads_ = kept;
      pos_ = 0;
    }
  }
  uint8_t *tail() { return buf_ + len_; }
  size_t   room() const { return len_ < cap_ ? cap_ - len_ : 0; }
  void     added(size_t n) {
    if (n == 0) return;
    if (shared_ && buf_[0] != kMarker) {   // len_ is 0
      memmove(buf_ + 1, buf_, n);
      buf_[0] = kMarker;
      ++n;
    }
    shared_ = false;
    len_ += n;
    // No entry left: the newest one covers these bytes too, with the later time.
    if (reads_ < kReads) ++reads_;
    read_[reads_ - 1] = Read{len_, clock_ms_};
  }

  // The next whole frame with a good check sum, or false (none, or the rest is for the next pass).
  bool next(Frame &f) {
    bool counted = false;
    for (;;) {
      if (pos_ < len_ && buf_[pos_] != kMarker) {
        const void *m = memchr(buf_ + pos_, kMarker, len_ - pos_);
        drop(m ? (size_t)((const uint8_t *)m - (buf_ + pos_)) : len_ - pos_);
      }
      const size_t have = len_ - pos_;
      if (have == 0) return false;
      const uint8_t *b = buf_ + pos_;
      const uint16_t n = have >= 3 ? (uint16_t)(b[1] | (b[2] << 8)) : 0;
      if (have >= 3 && (n == 0 || n > n_max_)) { drop(1); continue; }
      if (have < 3 || have < n + kOverhead) {
        // Time up: this start goes, and in this one look every incomplete one
        // behind it that is as old.
        if (clock_ms_ - readAt(pos_) <= kGiveUpMs) return false;
        if (!counted) ++counters.gave_up;
        counted = true;
        drop(1);
        continue;
      }
      if (summed_ >= kPassSumMax) return false;
      summed_ += n;
      if (G6::crc16_ccitt_false(b + 1, 3 + (size_t)n) != (uint16_t)(b[4 + n] | (b[5 + n] << 8))) {
        ++counters.bad_crc;
        drop(1);
        continue;
      }
      f = Frame{b[3], b[4], buf_ + pos_, (uint16_t)(n - 1)};
      return true;
    }
  }

  // Done with the frame next() gave.
  void release() {
    const uint8_t *b = buf_ + pos_;
    pos_ += (size_t)(b[1] | (b[2] << 8)) + kOverhead;
    if (buf_[pos_ - 1] != kMarker) return;
    if (pos_ == len_) shared_ = true;            // decided when the next byte is there
    else if (buf_[pos_] != kMarker) --pos_;
  }
  // A pass that did not read (the command or its reply is still pending): its
  // time does not count.
  void hold(uint32_t now_ms) { last_pass_ms_ = now_ms; }

  Counters counters;

 private:
  uint8_t *buf_;
  size_t   cap_;
  uint16_t n_max_;
  size_t   len_          = 0;   // bytes in buf_
  size_t   pos_          = 0;   // start of what is not looked at yet
  bool     shared_       = false;   // buf_ is empty and the frame before ended in the marker's value
  uint32_t last_pass_ms_ = 0;
  uint32_t clock_ms_     = 0;   // the passes' time, each at most kPassMaxMs
  // Which pass read which bytes: up to `end` at `at_ms`, oldest first.
  struct Read { size_t end; uint32_t at_ms; };
  static constexpr size_t kReads = 16;
  Read     read_[kReads] = {};
  size_t   reads_        = 0;
  size_t   summed_       = 0;   // bytes summed in this pass

  uint32_t readAt(size_t pos) const {
    size_t i = 0;
    while (i + 1 < reads_ && read_[i].end <= pos) ++i;
    return read_[i].at_ms;
  }
  void drop(size_t n) { counters.dropped += n; pos_ += n; }
};

}  // namespace FrameLink
