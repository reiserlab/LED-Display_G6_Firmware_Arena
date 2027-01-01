#pragma once

#include <Arduino.h>
#include "commands.h"
#include "constants.h"
#include "FrameLink.h"
#include "MessageSource.h"

// A command as the handlers read it. It lies in the receive buffer, and stays
// valid until SerialManager::commandConsumed().
struct ParsedCommand {
  uint8_t        cmd;
  const uint8_t *body;       // the arguments, behind the opcode
  uint16_t       body_len;
  // [length = 1 + body_len, opcode, arguments...]: the form handleBinaryCommand
  // and its handlers read. Only for commands of at most
  // short_command_byte_count_max bytes; nullptr for the others.
  const uint8_t *data;
  uint16_t       data_len;   // length + 1
};

// USB-CDC command source: frames of the host link (FrameLink.h, README.md
// "Host link") on the Teensy's USB Serial port.
//
// One command and one reply at a time. The next command is handed over only
// when the reply before it has been written to USB, so no reply overwrites
// another. A reply that USB has not taken whole after reply_wait_ms is
// dropped: a host that writes without reading still gets its Stop.
class SerialManager : public MessageSource {
 public:
  void begin();
  void serviceUsb();
  void flushResponses();

  // A command is waiting and may run: no reply is queued.
  bool hasCommand() const { return cmd_ready_ && resp_len_ == 0; }
  const ParsedCommand &command() const { return parsed_cmd_; }
  // Call when the command starts to run. Its request number goes on every
  // reply until the next call, also on one that is sent later (serviceI2c()).
  void startCommand() { reply_request_ = cmd_request_; ++frames_run_; }
  // True for a command that is longer than its opcode allows. The caller
  // answers status 1 and runs nothing.
  bool commandTooLong() const { return parsed_cmd_.data == nullptr
                                       && parsed_cmd_.cmd != AC::STREAM_FRAME_CMD
                                       && parsed_cmd_.cmd != AC::UPLOAD_CHUNK_CMD; }
  void refuseCommand() { reply_request_ = cmd_request_; ++refused_; }
  void commandConsumed();

  using MessageSource::sendResponse;  // keep the char* convenience overload
  void sendResponse(uint8_t cmd_echo, uint8_t status,
                    const uint8_t *payload, size_t payload_len) override;
  uint8_t lastResponseStatus() const override { return resp_len_ > 0 ? resp_buf_[FrameLink::kBodyAt] : 0xFF; }
  // Where the payload of the next reply goes, reply_payload_byte_count_max
  // bytes: a handler with a large payload builds it here and passes this
  // pointer to sendResponse(). Word-aligned from byte 12 on (0x8C reads the
  // card into it). Only while a command runs (no reply is queued then).
  uint8_t *replyPayload() override { return resp_buf_ + FrameLink::kBodyAt + 1; }

  // GET_LINK_COUNTERS (0x9C), counted since the start.
  uint32_t framesRun() const   { return frames_run_; }
  uint32_t refused() const     { return refused_; }
  uint32_t repliesSent() const { return replies_sent_; }
  uint32_t repliesDropped() const { return replies_dropped_; }
  const FrameLink::Counters &rxCounters() const { return frames_.counters; }

 private:
  // The 23 and 14 bytes in front put the data of an upload chunk (frame + 9)
  // and of a block read (frame + 18) on a 32-byte boundary: SdFat copies
  // sector by sector when the address is not word-aligned.
  static constexpr size_t RX_BUF_SIZE   = AC::constants::command_byte_count_max + FrameLink::kOverhead;
  static constexpr size_t RESP_BUF_SIZE = AC::constants::reply_payload_byte_count_max + 2 + FrameLink::kOverhead;
  alignas(32) uint8_t rx_mem_[23 + RX_BUF_SIZE];
  alignas(32) uint8_t resp_mem_[14 + RESP_BUF_SIZE];
  uint8_t *const resp_buf_ = resp_mem_ + 14;
  size_t         resp_len_ = 0;   // 0 = no reply waits
  size_t         resp_at_  = 0;   // how much of it USB has

  FrameLink::Parser frames_{rx_mem_ + 23, AC::constants::command_byte_count_max};
  uint8_t  usb_in_[1024];         // received, not yet parsed: usb_in_[usb_at_ ... usb_len_)
  size_t   usb_len_       = 0;
  size_t   usb_at_        = 0;
  ParsedCommand parsed_cmd_ = {};
  bool     cmd_ready_     = false;
  uint8_t  cmd_request_   = 0;
  uint8_t  reply_request_ = 0;
  uint32_t frames_run_    = 0;
  uint32_t refused_       = 0;
  uint32_t replies_sent_  = 0;
  uint32_t replies_dropped_ = 0;

  static constexpr uint32_t reply_wait_ms = 1000;
  uint32_t resp_ms_       = 0;       // when the reply was made
  bool     usb_full_      = false;   // a reply was dropped and USB has taken nothing since: the next one does not wait

  // Input that was no frame leaves a telemetry record (STATE telemetry, code
  // 0xED, arg = bytes dropped, up to 65535), at most one per interval.
  static constexpr uint32_t drop_record_interval_ms = 250;
  uint32_t dropped_recorded_ = 0;
  uint32_t drop_record_ms_   = 0;

  bool acceptFrame();
};
