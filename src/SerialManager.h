#pragma once

#include <Arduino.h>
#include "constants.h"
#include "MessageSource.h"
#include "NetworkManager.h"  // for ParsedCommand

// USB-CDC command source. Mirrors NetworkManager's interface but uses the
// Teensy's USB Serial port (`Serial`) instead of TCP. Accepts the same G4-
// compatible binary framing — `[length, cmd, params...]` for short commands
// and `[0x32, len_lo, len_hi, ...]` for stream frames — so a host can drive
// the controller via USB serial (e.g. browser Web Serial, pio device monitor,
// raw `cat` / `printf`).
//
// In DEBUG_SERIAL builds, the same USB CDC link is shared with DBG_PRINTF
// diagnostic output. The Teensy USB CDC pipe is bidirectional and packet-
// based, so binary command bytes from the host and text printf bytes from
// the firmware do not interfere on the wire — but a human-readable terminal
// monitor will show interleaved text and binary, which can look noisy.
class SerialManager : public MessageSource {
 public:
  void begin();
  void serviceUsb();
  void flushResponses();

  bool hasCommand() const { return cmd_ready_; }
  const ParsedCommand &command() const { return parsed_cmd_; }
  // rx_held_: bytes buffered behind this command have waited for its handler,
  // so the partial-command clock restarts at the next serviceUsb().
  void commandConsumed() override { cmd_ready_ = false; rx_held_ = true; }

  using MessageSource::sendResponse;  // keep the char* convenience overload
  void sendResponse(uint8_t cmd_echo, uint8_t status,
                    const uint8_t *payload, size_t payload_len) override;
  size_t readBulkBytes(uint8_t* buf, size_t max_len) override;
  size_t sendRaw(const uint8_t* buf, size_t len) override;
  uint8_t lastResponseStatus() const override { return resp_len_ > 0 ? resp_buf_[1] : 0xFF; }
  uint32_t resyncCount() const { return resync_count_; }

 private:
  static constexpr size_t RX_BUF_SIZE
      = AC::constants::stream_header_byte_count
        + AC::constants::frame_buf_byte_count_max + 16;
  uint8_t rx_buf_[RX_BUF_SIZE];
  size_t  rx_len_ = 0;

  ParsedCommand parsed_cmd_;
  bool cmd_ready_ = false;

  static constexpr size_t RESP_BUF_SIZE = AC::constants::byte_count_per_response_max;
  uint8_t resp_buf_[RESP_BUF_SIZE];
  size_t  resp_len_ = 0;

  // Receive recovery. A command still incomplete more than
  // partial_cmd_timeout_ms after its last byte was read (or after the command
  // before it was released) is dropped. After that, and after any byte
  // sequence the parser cannot frame, input is discarded until the host has
  // been quiet for resync_quiet_ms; a host that keeps sending stays
  // discarded until it pauses. No reply is sent for dropped input. Each event
  // is counted and, when telemetry is on, leaves a record (STATE telemetry,
  // code 0xED, arg = first byte of the dropped data).
  // KNOWN FAULT, not fixed (README.md, "A command left unfinished takes the
  // next bytes"; tests/test_serial_framing_host.py): until the timeout, the
  // next bytes the host writes complete the unfinished command, also when
  // they are a new command. `02 FF` then Stop `01 30` runs all on at range 1.
  // The timeout runs between two passes of serviceUsb(), not between two
  // arrivals: a held-up main loop reads a late Stop together with the part.
  static constexpr uint32_t partial_cmd_timeout_ms = 250;
  static constexpr uint32_t resync_quiet_ms        = 20;
  uint32_t last_rx_ms_   = 0;      // millis() when bytes were last read
  bool     rx_held_      = false;  // a command was pending or just consumed: restart the clock
  bool     resync_       = false;  // discarding input until the host goes quiet
  uint32_t resync_count_ = 0;

  void parseIncoming();
  void startResync(uint8_t first_byte);
};
