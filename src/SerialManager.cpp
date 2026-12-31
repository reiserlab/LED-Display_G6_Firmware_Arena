#include "SerialManager.h"
#include "BootDiag.h"
#include "commands.h"
#include "Health.h"
#include "Telemetry.h"

void SerialManager::begin() {
  // Teensy 4's USB CDC port. The baud rate is informational on USB CDC
  // (real transfers happen at USB bulk rates regardless), but the framework
  // requires a `Serial.begin()` call before reads/writes are honored.
  // Calling this in DEBUG_SERIAL builds where main.cpp also calls
  // Serial.begin() is harmless — Teensy core treats it as idempotent.
  Serial.begin(115200);
}

// Reads USB serial input without the core's multi-packet race.
//
// Serial.readBytes() calls usb_serial_read() for the whole length (and waits
// up to the stream timeout for the rest; this helper returns what is there,
// and its callers accumulate). That function
// masks the USB interrupt while it walks the receive packets, but re-arming a
// consumed packet (rx_queue_transfer) unmasks it again, so from the second
// packet on the USB interrupt can run between the steps of the walk. The
// interrupt appends new data to the packet being read and adds to the byte
// count the walk is updating, and the two then disagree: input ends up
// delayed by a fixed number of bytes, a stream frame never completes, and
// later commands are answered with replies to older data. Bench 2026-12-12
// (10-14 arena, 400 fps, non-blocking send, 6 kB stream frames): a stall
// within a few 8 s streaming trials, the controller's input 256 bytes behind
// the host; none in 440 trials with reads that cannot be interrupted.
//
// BASEPRI holds off the USB interrupt (priority 128, the core default) and
// everything at that priority or lower for one packet's worth of copying;
// unlike the NVIC enable bit and PRIMASK, nothing inside usb_serial_read()
// clears it. The mask must cover the USB interrupt's priority: main.cpp
// leaves IRQ_USB1 at the core default. Remove this helper when the pinned
// Teensy core (platformio.ini) keeps the interrupt masked for the whole walk.
// Cost: SPI/DMA, refresh-timer and DIO interrupts at priority 128 or lower
// wait for up to one such read.
static constexpr uint32_t usb_irq_priority = 128;
extern "C" int usb_serial_read(void *buffer, uint32_t size);
static int usbRead(uint8_t *p, size_t n) {
  size_t c = 0;
  while (c < n) {
    const size_t k = min(n - c, (size_t)512);
    uint32_t saved;
    __asm__ volatile("mrs %0, basepri" : "=r"(saved));
    // BASEPRI_MAX only ever tightens the mask: a caller's stricter mask stays.
    const uint32_t mask = usb_irq_priority;
    __asm__ volatile("msr basepri_max, %0\n isb" : : "r"(mask) : "memory");
    const int r = usb_serial_read(p + c, k);
    __asm__ volatile("msr basepri, %0\n isb" : : "r"(saved) : "memory");
    if (r <= 0) break;
    c += (size_t)r;
  }
  return (int)c;
}

void SerialManager::serviceUsb() {
  const uint32_t now = millis();
  if (cmd_ready_) {   // the previous command has not run, or its reply still waits
    frames_.hold(now);
    return;
  }
  frames_.pass(now);
  const int avail = Serial.available();
  if (avail > 0) {
    const size_t to_read = min((size_t)avail, frames_.room());
    if (to_read > 0) {
      const int n = usbRead(frames_.tail(), to_read);
      if (n > 0) frames_.added((size_t)n);
    }
  }
  FrameLink::Frame f;
  while (!cmd_ready_ && frames_.next(f)) {
    cmd_ready_ = accept(f);
    if (!cmd_ready_) frames_.release();
  }

  const uint32_t dropped = frames_.counters.dropped - dropped_recorded_;
  if (dropped > 0 && (uint32_t)(now - drop_record_ms_) >= drop_record_interval_ms) {
    Telemetry::state(Telemetry::ST_TELEMETRY, 0xED, (uint16_t)min(dropped, (uint32_t)0xFFFF));
    dropped_recorded_ = frames_.counters.dropped;
    drop_record_ms_   = now;
  }
}

// Put a good frame into the form the handlers read. False: it is not run.
bool SerialManager::accept(const FrameLink::Frame &f) {
  if (f.request == 0) {   // 0 is for frames the controller sends: no reply could name this command
    ++refused_;
    return false;
  }
  cmd_request_         = f.request;
  parsed_cmd_.cmd      = f.opcode;
  parsed_cmd_.body     = f.at + FrameLink::kBodyAt;
  parsed_cmd_.body_len = f.body_len;
  parsed_cmd_.data     = nullptr;
  parsed_cmd_.data_len = 0;
  const size_t n = (size_t)f.body_len + 1;
  if (f.opcode != AC::STREAM_FRAME_CMD && f.opcode != AC::UPLOAD_CHUNK_CMD
      && n <= AC::constants::short_command_byte_count_max) {
    // The byte in front of the opcode held the request number, which is kept
    // above: it becomes the length byte of the handlers' form.
    f.at[FrameLink::kBodyAt - 2] = (uint8_t)n;
    parsed_cmd_.data     = f.at + FrameLink::kBodyAt - 2;
    parsed_cmd_.data_len = (uint16_t)(n + 1);
  }
  return true;
}

void SerialManager::commandConsumed() {
  if (!cmd_ready_) return;
  cmd_ready_ = false;
  frames_.release();
}

void SerialManager::flushResponses() {
  if (resp_len_ == 0) return;

  // Never block on a host that does not read: the reply waits here until the
  // USB buffers take all of it, and the next command waits behind it
  // (hasCommand()).
  if (Serial.availableForWrite() < (int)resp_len_) return;

  Health::mark(Health::OP_USB_WRITE);  // #50 breadcrumb: USB CDC write + flush
  // Short only when USB goes away in this moment: the host then sees no whole reply.
  if (Serial.write(resp_buf_, resp_len_) == resp_len_) ++replies_sent_;
  Serial.flush();
  Health::clear();
  resp_len_ = 0;
}

void SerialManager::sendResponse(uint8_t cmd_echo, uint8_t status,
                                 const uint8_t *payload, size_t payload_len) {
  uint8_t *body = resp_buf_ + FrameLink::kBodyAt;
  if (payload == nullptr || payload_len > AC::constants::reply_payload_byte_count_max) payload_len = 0;
  if (payload_len > 0 && payload != body + 1) memmove(body + 1, payload, payload_len);
  body[0]   = status;
  resp_len_ = FrameLink::seal(resp_buf_, reply_request_, cmd_echo, 1 + payload_len);
}

#ifdef DEBUG_SERIAL
void debugPrintf(const char *format, ...) {
  constexpr size_t cap = AC::constants::debug_text_byte_count_max;
  uint8_t frame[1 + cap + FrameLink::kOverhead];   // 1: the kind; the NUL of vsnprintf falls on the check sum
  char *text = (char *)frame + FrameLink::kBodyAt;
  int n = snprintf(text, cap + 1, "[%lu] ", millis());
  va_list args;
  va_start(args, format);
  n += vsnprintf(text + n, cap + 1 - n, format, args);
  va_end(args);
  debugTextFrame(frame, min((size_t)n, cap));
}
#endif
