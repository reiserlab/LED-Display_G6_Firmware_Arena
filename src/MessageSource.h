#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>

// Where the reply of the command being handled goes. CommandProcessor and its
// handlers know this interface only; SerialManager (USB) is the one that
// implements it.
class MessageSource {
 public:
  virtual ~MessageSource() = default;

  // Queue the reply of the command that runs: its opcode, a status (0 = done)
  // and a payload, ASCII text for a person or raw bytes for a program. Every
  // command gets exactly one.
  virtual void sendResponse(uint8_t cmd_echo, uint8_t status,
                            const uint8_t *payload, size_t payload_len) = 0;

  // The same with a NUL-terminated ASCII message.
  void sendResponse(uint8_t cmd_echo, uint8_t status, const char *message) {
    sendResponse(cmd_echo, status,
                 reinterpret_cast<const uint8_t *>(message),
                 message ? strlen(message) : 0);
  }

  // A place to build a large payload without a second copy (SerialManager.h).
  virtual uint8_t *replyPayload() = 0;

  // Status byte of the reply queued by the command currently being dispatched,
  // or 0xFF if none is queued. Read by CommandProcessor right after dispatch
  // for the telemetry CMD record (Telemetry.h).
  virtual uint8_t lastResponseStatus() const = 0;
};
