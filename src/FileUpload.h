#pragma once
#include <Arduino.h>
#include <SD.h>
#include "constants.h"

class SdManager;

// A file sent by the host in chunks: UPLOAD_BEGIN, _CHUNK, _COMMIT, _CANCEL
// (0x87, 0x89, 0x8B, 0x8D; commands.h). One upload at a time.
//
// The bytes go to a temporary file in the card's root. The target is touched
// only by commit(), after size and CRC-32 fit, so a host that disappears, a
// restart or a full card leaves the old file as it was. Whether a display
// runs is the caller's check: nothing here looks at it.
class FileUpload {
 public:
  explicit FileUpload(SdManager &sd) : sd_(sd) {}

  static constexpr uint16_t kTargetStaging  = 0;        // /patterns/pattern.temp, which 0x83 then names
  static constexpr uint16_t kTargetFirmware = 0xFF02;   // panel firmware image
  static constexpr uint32_t kIdleMs         = 30000;    // without a chunk for this long the upload ends

  // Each returns 0 or a status of the reply; error() is then its text.
  uint8_t begin(uint16_t target, uint32_t size, uint32_t crc32);
  uint8_t chunk(uint32_t offset, const uint8_t *data, size_t len);
  uint8_t commit(uint32_t &crc32_out);
  void    cancel();   // also forgets the last commit
  void    service() { if (open_ && (uint32_t)(millis() - last_ms_) >= kIdleMs) cancel(); }

  const char *error() const { return error_; }
  bool        open() const { return open_; }
  uint32_t    nextOffset() const { return written_; }

 private:
  SdManager  &sd_;
  FsFile      file_;              // SdFat's own file: its sync() and close() say whether the card took the bytes
  bool        open_       = false;
  uint16_t    target_     = 0;
  uint32_t    size_       = 0;
  uint32_t    crc_want_   = 0;
  uint32_t    crc_        = 0;    // running
  uint32_t    written_    = 0;
  uint32_t    last_at_    = 0;    // the last chunk, to know it again when its reply was lost
  uint32_t    last_len_   = 0;
  uint32_t    last_ms_    = 0;
  bool        committed_  = false;   // the last upload is in its place; crc_want_ is its CRC-32
  const char *error_      = "";

  uint8_t fail(uint8_t status, const char *text) { error_ = text; return status; }
  uint8_t end(uint8_t status, const char *text) { cancel(); return fail(status, text); }
};
