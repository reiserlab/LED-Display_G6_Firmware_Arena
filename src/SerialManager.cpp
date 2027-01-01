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
  if (cmd_ready_) return;   // the command before has not run: its reply, or the one before that, still waits
  // The bound is for a host that sends without end: the largest frame, every
  // byte escaped, takes about one pass.
  for (size_t taken = 0; taken < 2 * RX_BUF_SIZE; ) {
    if (usb_at_ == usb_len_) {
      const int avail = Serial.available();
      const int n = avail > 0 ? usbRead(usb_in_, min((size_t)avail, sizeof(usb_in_))) : 0;
      usb_at_  = 0;
      usb_len_ = n > 0 ? (size_t)n : 0;
      if (usb_len_ == 0) break;
    }
    const size_t used = frames_.feed(usb_in_ + usb_at_, usb_len_ - usb_at_);
    usb_at_ += used;
    taken   += used;
    if (frames_.ready()) {
      cmd_ready_ = acceptFrame();
      if (cmd_ready_) break;
      frames_.release();
    }
  }

  const uint32_t now = millis();
  const uint32_t dropped = frames_.counters.dropped - dropped_recorded_;
  if (dropped > 0 && (uint32_t)(now - drop_record_ms_) >= drop_record_interval_ms) {
    Telemetry::state(Telemetry::ST_TELEMETRY, 0xED, (uint16_t)min(dropped, (uint32_t)0xFFFF));
    dropped_recorded_ = frames_.counters.dropped;
    drop_record_ms_   = now;
  }
}

// Put a good frame into the form the handlers read. False: it is not run.
bool SerialManager::acceptFrame() {
  if (frames_.request() == 0) {   // 0 is for frames the controller sends: no reply could name this command
    ++refused_;
    return false;
  }
  uint8_t *const body  = frames_.body();
  cmd_request_         = frames_.request();
  parsed_cmd_.cmd      = frames_.opcode();
  parsed_cmd_.body     = body;
  parsed_cmd_.body_len = frames_.bodyLen();
  parsed_cmd_.data     = nullptr;
  parsed_cmd_.data_len = 0;
  const size_t n = (size_t)parsed_cmd_.body_len + 1;
  if (parsed_cmd_.cmd != AC::STREAM_FRAME_CMD && parsed_cmd_.cmd != AC::UPLOAD_CHUNK_CMD
      && n <= AC::constants::short_command_byte_count_max) {
    // The byte in front of the opcode held the request number, which is kept
    // above: it becomes the length byte of the handlers' form.
    body[-2] = (uint8_t)n;
    parsed_cmd_.data     = body - 2;
    parsed_cmd_.data_len = (uint16_t)(n + 1);
  }
  return true;
}

void SerialManager::commandConsumed() {
  if (!cmd_ready_) return;
  cmd_ready_ = false;
  frames_.release();
}

// Never blocks on a host that does not read: USB gets what it has room for (a
// reply can be larger than all its buffers), the rest waits here, and the next
// command waits behind it (hasCommand()).
void SerialManager::flushResponses() {
  if (resp_len_ == 0) return;
  Health::mark(Health::OP_USB_WRITE);  // #50 breadcrumb: USB CDC write + flush
  bool gone = false;                   // USB is not connected, or went away in this moment
  while (resp_at_ < resp_len_ && !gone) {
    uint8_t out[512];
    const int room = Serial.availableForWrite();
    if (room < 2) break;               // 2: an escaped byte is never parted
    const size_t n = FrameLink::escape(resp_buf_, resp_len_, resp_at_, out, min((size_t)room, sizeof(out)));
    gone      = Serial.write(out, n) != n;
    usb_full_ = false;
  }
  if (resp_at_ == resp_len_ || gone) {
    Serial.flush();
    ++(gone ? replies_dropped_ : replies_sent_);
    resp_len_ = 0;
  } else if (usb_full_ || (uint32_t)(millis() - resp_ms_) >= reply_wait_ms) {
    ++replies_dropped_;                // sent in part, it is an unfinished frame to the host
    resp_len_ = 0;
    usb_full_ = true;
  }
  Health::clear();
#ifdef DEBUG_SERIAL
  debug_text_hold = resp_len_ > 0 && resp_at_ > 0;
#endif
}

void SerialManager::sendResponse(uint8_t cmd_echo, uint8_t status,
                                 const uint8_t *payload, size_t payload_len) {
  uint8_t *body = resp_buf_ + FrameLink::kBodyAt;
  if (payload == nullptr || payload_len > AC::constants::reply_payload_byte_count_max) payload_len = 0;
  if (payload_len > 0 && payload != body + 1) memmove(body + 1, payload, payload_len);
  body[0]   = status;
  resp_at_  = 0;
  resp_ms_  = millis();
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
