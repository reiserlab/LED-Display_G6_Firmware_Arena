#include "FileUpload.h"
#include "Crc.h"
#include "SdManager.h"

using namespace AC::constants;

uint8_t FileUpload::begin(uint16_t target, uint32_t size, uint32_t crc32) {
  cancel();   // an upload that was left open
  if (!sd_.available()) return fail(CE_SD_NOT_PRESENT, "SD card not present");
  if (size == 0) return fail(1, "Empty upload not supported");
  if (target != kTargetFirmware && target > sd_.patternCount()) return fail(1, "Index out of range");
  SD.remove(upload_temp_path);   // left by a restart
  file_ = SD.sdfs.open(upload_temp_path, O_RDWR | O_CREAT);
  if (!file_) return fail(1, "SD open failed");
  open_       = true;
  target_     = target;
  size_       = size;
  crc_want_   = crc32;
  crc_        = 0xFFFFFFFFu;
  written_    = 0;
  last_at_    = 0;
  last_len_   = 0;
  last_ms_    = millis();
  return 0;
}

uint8_t FileUpload::chunk(uint32_t offset, const uint8_t *data, size_t len) {
  if (!open_) return fail(CE_NO_UPLOAD, "No upload is open");
  if (len == 0 || len > upload_chunk_byte_count_max) return fail(1, "Expected 1 to 4096 bytes");
  // The last chunk once more: its reply did not reach the host. Its bytes are not
  // compared: those written first count, and commit() checks them.
  if (last_len_ > 0 && offset == last_at_ && len == last_len_) {
    last_ms_ = millis();
    return 0;
  }
  if (offset != written_) return fail(CE_BAD_PAYLOAD_LEN, "");
  if (len > size_ - written_) return fail(1, "More bytes than the begin named");
  if (file_.write(data, len) != len) return end(1, "SD write error (card full?)");
  crc_      = G6::crc32_update(crc_, data, len);
  last_at_  = offset;
  last_len_ = (uint32_t)len;
  written_ += (uint32_t)len;
  last_ms_  = millis();
  return 0;
}

uint8_t FileUpload::commit(uint32_t &crc32_out) {
  crc32_out = crc_want_;
  if (committed_) return 0;   // once more: its reply did not reach the host
  if (!open_) return fail(CE_NO_UPLOAD, "No upload is open");
  const uint32_t crc = crc_ ^ 0xFFFFFFFFu;
  if (written_ != size_) return end(CE_FRAME_CRC, "Fewer bytes than the begin named");
  if (crc != crc_want_)  return end(CE_FRAME_CRC, "CRC-32 does not match");
  const bool pattern = target_ != kTargetFirmware && target_ != kTargetStaging;
  if (!file_.sync() || (uint32_t)file_.fileSize() != size_) return end(1, "SD write error (card full?)");

  // /patterns and /firmware are gone after a format (0x8F); mkdir on an
  // existing one does nothing.
  char path[SdManager::path_byte_count_max];
  if (target_ == kTargetFirmware) {
    SD.mkdir(firmware_dir);
    snprintf(path, sizeof(path), "%s", firmware_path);
  } else {
    SD.mkdir(pattern_dir);
    snprintf(path, sizeof(path), "%s/%s", pattern_dir, pattern ? sd_.patternName(target_) : pattern_temp_name);
  }

  open_ = false;
  if (!file_.close()) {
    SD.remove(upload_temp_path);
    return fail(1, "SD write error (card full?)");
  }
  // The old file is moved aside first and comes back when the new one cannot
  // take its place, here or at the next start (settleReplaced()). An index
  // that named these bytes names others from here on (0x8C readers compare the
  // generation), also for the staging file: a pattern can have been renamed to
  // its name.
  sd_.closePattern();
  sd_.bumpGeneration();
  SdManager::settleReplaced(path);
  char old_path[SdManager::path_byte_count_max];
  snprintf(old_path, sizeof(old_path), "%s%s", path, replaced_suffix);
  const bool had_old = SD.exists(path);
  if (had_old && !SD.rename(path, old_path)) {
    SdManager::settleReplaced(path);
    SD.remove(upload_temp_path);
    return fail(1, "The old file could not be moved");
  }
  if (!SD.rename(upload_temp_path, path)) {
    SdManager::settleReplaced(path);
    SD.remove(upload_temp_path);
    return fail(1, "The new file could not be put in its place");
  }
  if (had_old) SD.remove(old_path);
  committed_ = true;
  return 0;
}

void FileUpload::cancel() {
  committed_ = false;
  if (!open_) return;
  file_.close();
  open_ = false;
  SD.remove(upload_temp_path);
}
