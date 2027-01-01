#include "SdManager.h"
#include "Crc.h"

#include "ArenaRows.h"

using namespace AC;
using namespace AC::constants;

namespace {

// Case-insensitive check for a trailing ".pat" extension.
bool hasPatExtension(const char *name) {
  size_t n = strlen(name);
  if (n < 4) return false;
  const char *ext = name + (n - 4);
  return ext[0] == '.' &&
         (ext[1] == 'p' || ext[1] == 'P') &&
         (ext[2] == 'a' || ext[2] == 'A') &&
         (ext[3] == 't' || ext[3] == 'T');
}

uint16_t le16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }

// FNV-1a 32-bit hash over all sorted pattern filenames (each followed by '\n').
// Produces the Pattern Set ID written to MANIFEST.txt.
uint32_t patternSetId(const char (*names)[AC::constants::pattern_name_byte_count],
                      uint16_t count) {
  uint32_t h = 2166136261u;
  for (uint16_t i = 0; i < count; ++i) {
    for (const char *p = names[i]; *p; ++p) { h ^= (uint8_t)*p; h *= 16777619u; }
    h ^= (uint8_t)'\n'; h *= 16777619u;
  }
  return h;
}

}  // namespace

bool SdManager::begin() {
  mounted_ = SD.begin(BUILTIN_SDCARD);
  pattern_count_ = 0;
  if (mounted_) {
    settleReplaced(firmware_path);
    char staging[path_byte_count_max];
    snprintf(staging, sizeof(staging), "%s/%s", pattern_dir, pattern_temp_name);
    settleReplaced(staging);
    scanPatterns();
    for (uint16_t i = 0; i < pattern_count_; ++i)
      strcpy(origin_names_[i], names_[i]);
    if (!writeManifest())
      DBG_PRINTF("[sd] manifest write failed at boot\n");
    DBG_PRINTF("[sd] mounted, %u pattern(s) in %s\n",
               (unsigned)pattern_count_, pattern_dir);
  } else {
    DBG_PRINTF("[sd] no card / mount failed\n");
  }
  return mounted_;
}

// FLASHMEM: cold (runs at mount and after a card change), kept out of RAM1 so its code stays
// below the next 32 KB step (a step costs 32 KB of stack).
FLASHMEM void SdManager::scanPatterns() {
  File dir = SD.open(pattern_dir);
  if (!dir || !dir.isDirectory()) {
    if (dir) dir.close();
    return;
  }

  constexpr size_t suffix_len = sizeof(replaced_suffix) - 1;
  char replaced[pattern_name_byte_count + suffix_len] = "";   // one at most: a commit ends before the next begins
  for (;;) {
    File entry = dir.openNextFile();
    if (!entry) break;
    if (!entry.isDirectory()) {
      const char *name = entry.name();
      const size_t len = name ? strlen(name) : 0;
      if (len > suffix_len && len < sizeof(replaced) && strcmp(name + len - suffix_len, replaced_suffix) == 0)
        strcpy(replaced, name);
      if (name && name[0] != '.' && hasPatExtension(name) &&
          strlen(name) < pattern_name_byte_count &&
          pattern_count_ < pattern_max_count) {
        // Insertion sort into names_ to keep the list alphabetical so the
        // 1-based pattern ID is stable across reboots.
        uint16_t pos = pattern_count_;
        while (pos > 0 && strcmp(names_[pos - 1], name) > 0) {
          strcpy(names_[pos], names_[pos - 1]);
          --pos;
        }
        strcpy(names_[pos], name);
        ++pattern_count_;
      }
    }
    entry.close();
  }
  dir.close();

  if (replaced[0]) {
    replaced[strlen(replaced) - suffix_len] = '\0';
    char path[path_byte_count_max];
    snprintf(path, sizeof(path), "%s/%s", pattern_dir, replaced);
    const bool listed = SD.exists(path);   // as an empty file
    if (settleReplaced(path) && !listed && hasPatExtension(replaced) && pattern_count_ < pattern_max_count)
      insertSorted(replaced, replaced);
  }
}

// Where a file's data starts on the card; 0: no such file, or it is empty.
FLASHMEM static uint32_t dataAt(const char *path) {
  FsFile f = SD.sdfs.open(path, O_RDONLY);
  if (!f) return 0;
  const uint32_t at = f.fileSize() > 0 ? f.firstSector() : 0;
  f.close();
  return at;
}

FLASHMEM static void setAside(const char *path) {
  char aside[sizeof(upload_same_path) + 1];
  for (unsigned i = 0; i < 10; ++i) {
    snprintf(aside, sizeof(aside), "%s%u", upload_same_path, i);
    if (!SD.exists(aside)) { SD.rename(path, aside); return; }
  }
}

FLASHMEM bool SdManager::settleReplaced(const char *path) {
  char old_path[path_byte_count_max];
  snprintf(old_path, sizeof(old_path), "%s%s", path, replaced_suffix);
  const uint32_t at = dataAt(path);
  if (at != 0 && dataAt(upload_temp_path) == at) setAside(upload_temp_path);
  if (!SD.exists(old_path)) return false;
  if (at == 0) {
    SD.remove(path);   // empty: the new name was written, its data was not
    return SD.rename(old_path, path);
  }
  if (dataAt(old_path) == at) setAside(old_path);
  else SD.remove(old_path);
  return false;
}

uint8_t SdManager::validateHeaderBytes(const uint8_t *hdr) {
  // Magic "G6PT".
  if (hdr[0] != 'G' || hdr[1] != '6' || hdr[2] != 'P' || hdr[3] != 'T') {
    return CE_HEADER_CRC;
  }
  // Format version = high nibble of byte 4.
  if (((hdr[4] >> 4) & 0x0F) != pattern_format_version) return CE_HEADER_CRC;
  // Header CRC-8/AUTOSAR over bytes 0-16.
  if (G6::crc8_autosar(hdr, pattern_header_byte_count - 1) !=
      hdr[pattern_header_byte_count - 1]) {
    return CE_HEADER_CRC;
  }
  if (le16(hdr + 6) == 0) return CE_HEADER_CRC;     // 0 frames is invalid
  uint8_t gs = hdr[10];
  if (gs != 1 && gs != 2) return CE_HEADER_CRC;
  return CE_NONE;
}

uint8_t SdManager::validateHeader(const uint8_t *hdr) {
  uint8_t err = validateHeaderBytes(hdr);
  if (err != CE_NONE) return err;

  uint16_t frame_count = le16(hdr + 6);
  uint8_t  row = hdr[8];
  uint8_t  col = hdr[9];
  uint8_t  gs  = hdr[10];

  // Kept for the refusal text of every CE_ARENA_MISMATCH below.
  refused_rows_ = row;
  refused_cols_ = col;

  uint16_t num_panels = (uint16_t)row * col;
  if (num_panels == 0 || num_panels > arena_panel_count_max) {
    return CE_ARENA_MISMATCH;
  }
  // Panel-mask popcount must not exceed the declared grid size.
  uint16_t mask_bits = 0;
  for (uint8_t i = 0; i < 6; ++i) mask_bits += __builtin_popcount(hdr[11 + i]);
  if (mask_bits > num_panels) return CE_ARENA_MISMATCH;

  // The file must have the build's columns and at least the active rows
  // (ArenaRows.h). With more rows, rows 1..active are sent and the others are
  // skipped (PatternFit.h); fewer rows or other columns would misroute against
  // the panel-set table.
  if (PatternFit::fit(row, col, ArenaRows::rows(), panel_count_per_frame_col) == PatternFit::kRefused) {
    return CE_ARENA_MISMATCH;
  }

  info_.frame_count = frame_count;
  info_.row_count   = row;
  info_.col_count   = col;
  info_.gs_val      = gs;
  info_.block_size  = (gs == 1) ? panel_block_byte_count_gs2
                                : panel_block_byte_count_gs16;
  info_.num_panels  = num_panels;
  info_.sent_panels = ArenaRows::panels();   // <= num_panels; openPattern is repeated after a row change (0xD3 closes the file)
  info_.frame_size  = (uint32_t)pattern_frame_prefix_byte_count
                      + (uint32_t)num_panels * info_.block_size
                      + pattern_frame_crc_byte_count;
  return CE_NONE;
}

const char* SdManager::patternName(uint16_t pattern_id) const {
  if (pattern_id == 0 || pattern_id > pattern_count_) return nullptr;
  return names_[pattern_id - 1];
}

const char* SdManager::patternOrigin(uint16_t pattern_id) const {
  if (pattern_id == 0 || pattern_id > pattern_count_) return nullptr;
  return origin_names_[pattern_id - 1];
}

void SdManager::rescan() {
  ++generation_;
  pattern_count_ = 0;
  memset(names_, 0, sizeof(names_));
  if (mounted_) {
    scanPatterns();
    for (uint16_t i = 0; i < pattern_count_; ++i)
      strcpy(origin_names_[i], names_[i]);
  }
}

uint8_t SdManager::deletePattern(uint16_t pattern_id) {
  if (!mounted_) return CE_SD_NOT_PRESENT;

  char path[sizeof(pattern_dir) + pattern_name_byte_count + 1];
  if (pattern_id == 0) {
    snprintf(path, sizeof(path), "%s/%s", pattern_dir, pattern_temp_name);
    if (!SD.exists(path)) return CE_BAD_PARAM;
  } else {
    if (pattern_id > pattern_count_) return CE_BAD_PARAM;
    if (file_open_ && open_id_ == pattern_id) {
      file_.close();
      file_open_ = false;
    }
    snprintf(path, sizeof(path), "%s/%s", pattern_dir, names_[pattern_id - 1]);
  }

  if (!SD.remove(path)) return CE_SD_FILE_ERROR;

  if (pattern_id > 0) removeAt(pattern_id - 1);

  if (!writeManifest()) return CE_MANIFEST_WRITE_ERROR;
  return CE_NONE;
}

namespace {
// Discards SdFat's format-progress text. SD.format()'s default Print& target
// is Serial -- the same USB-CDC pipe that carries [length, status, echo]
// binary response frames -- and FatFormatter/ExFatFormatter write plain-text
// progress ("Writing FAT ", ".", "Format Done\r\n", ...) to whatever Print&
// they're given whenever it's non-null, with no way to suppress it short of
// passing a sink that swallows the bytes. Letting that text reach Serial
// would interleave raw ASCII into the middle of the response stream and
// desync any host parsing binary frames.
class NullPrint : public Print {
 public:
  size_t write(uint8_t) override { return 1; }
  size_t write(const uint8_t *, size_t size) override { return size; }
};
NullPrint g_null_print;
}  // namespace

uint8_t SdManager::purgeMemory() {
  if (!mounted_) return CE_SD_NOT_PRESENT;

  if (file_open_) {
    file_.close();
    file_open_ = false;
  }

  ++generation_;   // before the format: a failed one may still have changed the card
  if (!SD.format(0, 0, g_null_print)) return CE_SD_FORMAT_ERROR;

  pattern_count_ = 0;

  if (!writeManifest()) return CE_MANIFEST_WRITE_ERROR;
  return CE_NONE;
}

uint8_t SdManager::renamePattern(uint16_t pattern_id, const char* new_name,
                                  uint16_t* new_idx_out) {
  if (!mounted_) return CE_SD_NOT_PRESENT;

  char old_path[sizeof(pattern_dir) + pattern_name_byte_count + 1];
  char saved_origin[pattern_name_byte_count];

  if (pattern_id == 0) {
    snprintf(old_path, sizeof(old_path), "%s/%s", pattern_dir, pattern_temp_name);
    saved_origin[0] = '\0';  // filled in below with resolved candidate name
  } else {
    if (pattern_id > pattern_count_) return CE_BAD_PARAM;
    if (file_open_ && open_id_ == pattern_id) {
      file_.close();
      file_open_ = false;
    }
    snprintf(old_path, sizeof(old_path), "%s/%s", pattern_dir,
             names_[pattern_id - 1]);
    strcpy(saved_origin, origin_names_[pattern_id - 1]);  // preserve origin
  }

  // Resolve a unique target name: if new_name already exists, prepend an
  // increasing counter prefix until the name is free.
  char candidate[pattern_name_byte_count];
  strncpy(candidate, new_name, sizeof(candidate) - 1);
  candidate[sizeof(candidate) - 1] = '\0';

  char new_path[sizeof(pattern_dir) + pattern_name_byte_count + 1];
  snprintf(new_path, sizeof(new_path), "%s/%s", pattern_dir, candidate);

  for (uint16_t n = 1; SD.exists(new_path) && n <= 999; ++n) {
    snprintf(candidate, sizeof(candidate), "X%03u_%s", (unsigned)n, new_name);
    snprintf(new_path, sizeof(new_path), "%s/%s", pattern_dir, candidate);
  }

  if (!SD.rename(old_path, new_path)) return CE_SD_FILE_ERROR;

  // Update in-memory list: remove old entry, insert at new sorted position.
  if (pattern_id > 0) removeAt(pattern_id - 1);

  // Origin: first name assigned when coming from pattern.temp; preserved otherwise.
  const char* origin = (pattern_id == 0) ? candidate : saved_origin;
  insertSorted(candidate, origin);

  if (new_idx_out) {
    *new_idx_out = 0;
    for (uint16_t i = 0; i < pattern_count_; ++i) {
      if (strncmp(names_[i], candidate, pattern_name_byte_count) == 0) {
        *new_idx_out = i + 1;
        break;
      }
    }
  }

  if (!writeManifest()) return CE_MANIFEST_WRITE_ERROR;
  return CE_NONE;
}

uint8_t SdManager::openPattern(uint16_t pattern_id) {
  if (!mounted_) return CE_SD_NOT_PRESENT;
  if (pattern_id == 0 || pattern_id > pattern_count_) return CE_BAD_PARAM;

  // Already open and validated — reuse the handle ONLY if it was opened under the
  // seek mode now requested (SET_SD_DIAG bit0 must take effect on a same-pattern
  // restart too; Codex round 3) and the pattern list has not changed since: an
  // upload, rename or delete moves the IDs, so the same ID may be another file.
  if (file_open_ && open_id_ == pattern_id && applied_legacy_seek_ == legacy_seek_ &&
      open_generation_ == generation_) {
    return CE_NONE;
  }

  if (file_open_) {
    file_.close();
    file_open_ = false;
  }
  contiguous_ = false;

  char path[sizeof(pattern_dir) + pattern_name_byte_count + 1];
  snprintf(path, sizeof(path), "%s/%s", pattern_dir, names_[pattern_id - 1]);

  // SdFat FsFile directly (SD.sdfs is the SdFs the Teensy SD wrapper sits on):
  // exposes contiguousRange() / seekSet(), which the File wrapper hides.
  file_ = SD.sdfs.open(path, O_RDONLY);
  if (!file_) {
    DBG_PRINTF("[sd] open failed: %s\n", path);
    return CE_SD_FILE_ERROR;
  }

  uint8_t hdr[pattern_header_byte_count];
  if (file_.read(hdr, pattern_header_byte_count) != pattern_header_byte_count) {
    file_.close();
    return CE_SD_FILE_ERROR;
  }

  uint8_t err = validateHeader(hdr);
  if (err != CE_NONE) {
    file_.close();
    DBG_PRINTF("[sd] header invalid (err=%u): %s\n", (unsigned)err, path);
    return err;
  }

  // One FAT-chain walk now (contiguousRange), so that no seek walks it later.
  // On a contiguous file SdFat sets FILE_FLAG_CONTIGUOUS as a side effect and
  // FatFile::seekSet() becomes m_firstCluster + n. A fragmented file returns
  // false and keeps the chain-walking seek; the caller logs which (sd_layout).
  if (!legacy_seek_) {
    uint32_t bgn = 0, end = 0;
    contiguous_ = file_.contiguousRange(&bgn, &end);
    (void)bgn; (void)end;
  }  // legacy_seek_ (SET_SD_DIAG bit0): leave the flag clear → FatFile::seekSet walks the chain (A/B arm).
     // NOTE: on exFAT the contiguous flag is set at open by the library itself, so the legacy arm only
     // reproduces the chain walk on FAT16/FAT32 volumes (sd_layout bit1 tells which).
  applied_legacy_seek_ = legacy_seek_;
  file_.seekSet(pattern_header_byte_count);  // contiguousRange leaves the position alone; be explicit

  file_open_ = true;
  ++open_serial_;
  open_id_   = pattern_id;
  open_generation_ = generation_;
  DBG_PRINTF("[sd] opened id=%u %s frames=%u gs=%u block=%u contiguous=%u\n",
             (unsigned)pattern_id, path, (unsigned)info_.frame_count,
             (unsigned)info_.gs_val, (unsigned)info_.block_size, (unsigned)contiguous_);
  return CE_NONE;
}

uint8_t SdManager::fatType() const {
  if (!mounted_ || SD.sdfs.vol() == nullptr) return 0;
  return SD.sdfs.vol()->fatType();
}

uint32_t SdManager::sectorsPerCluster() const {
  if (!mounted_ || SD.sdfs.vol() == nullptr) return 0;
  return SD.sdfs.vol()->sectorsPerCluster();
}

uint32_t SdManager::bytesPerCluster() const {
  if (!mounted_ || SD.sdfs.vol() == nullptr) return 0;
  return SD.sdfs.vol()->bytesPerCluster();
}

bool SdManager::cardInfo(CardInfo &out) const {
  out = CardInfo{};
  if (!mounted_) return false;
  SdCard *c = SD.sdfs.card();
  if (c == nullptr) return false;
  out.card_type         = c->type();
  out.fat_type          = fatType();
  out.bytes_per_cluster = bytesPerCluster();
  cid_t cid;
  if (c->readCID(&cid)) {          // memcpy of the CID cached at SD.begin() — no card traffic
    memcpy(out.cid, &cid, sizeof(out.cid));
    out.cid_valid = true;
  }
  csd_t csd;
  if (c->readCSD(&csd)) {
    out.sectors   = sdCardCapacity(&csd);
    out.csd_valid = true;
  }
  return true;
}

uint8_t SdManager::readFrame(uint16_t frame_index, uint8_t *dest,
                             size_t dest_cap) {
  // A call that ends before the card is touched reports no phase of an earlier read.
  last_seek_us_ = last_body_us_ = last_tail_us_ = 0;
  if (!mounted_) return CE_SD_NOT_PRESENT;
  if (!file_open_) return CE_SD_FILE_ERROR;
  if (frame_index >= info_.frame_count) return CE_BAD_PARAM;

  // Frame body = prefix + panel blocks (everything except the CRC-16 trailer).
  // The caller gets the blocks of the panels it drives; a file with more rows
  // has more blocks behind them, read here for the CRC and not kept.
  const PatternFit::FrameRead fr = PatternFit::frameRead(
      info_.num_panels, info_.sent_panels, info_.block_size, pattern_frame_prefix_byte_count, dest_cap);
  if (!fr.ok) return CE_BAD_PARAM;

  uint32_t offset = pattern_header_byte_count
                    + (uint32_t)frame_index * info_.frame_size;
  // Per-phase timing (sd_slow attribution): seek = FAT-chain walk or O(1) on a
  // contiguous file; body = the multi-sector data read (one CMD18 restart when
  // non-sequential); tail = the 2-byte CRC trailer (usually the cached sector).
  uint32_t t = micros();
  bool ok = file_.seekSet(offset);
  last_seek_us_ = micros() - t;
  if (!ok) { last_body_us_ = last_tail_us_ = 0; return CE_SD_FILE_ERROR; }

  // last_body_us_ is card time only, as before: the CRC is computed outside it.
  t = micros();
  ok = (size_t)file_.read(dest, fr.first) == fr.first;
  last_body_us_ = micros() - t;
  uint16_t crc = ok ? G6::crc16_ccitt_false_update(0xFFFF, dest, fr.first) : 0;
  // Only when the file's frame is larger than the caller's buffer (a file with
  // more rows than this build has): the blocks that are not sent, in pieces.
  uint8_t skip[512];
  for (uint32_t left = fr.rest; ok && left > 0;) {
    const size_t n = left < sizeof(skip) ? (size_t)left : sizeof(skip);
    t = micros();
    ok = (size_t)file_.read(skip, n) == n;
    last_body_us_ += micros() - t;
    if (ok) crc = G6::crc16_ccitt_false_update(crc, skip, n);
    left -= n;
  }
  if (!ok) { last_tail_us_ = 0; return CE_SD_FILE_ERROR; }

  uint8_t crc_bytes[pattern_frame_crc_byte_count];
  t = micros();
  ok = (size_t)file_.read(crc_bytes, pattern_frame_crc_byte_count) == pattern_frame_crc_byte_count;
  last_tail_us_ = micros() - t;
  if (!ok) return CE_SD_FILE_ERROR;

  // Frame magic "FR".
  if (dest[0] != 'F' || dest[1] != 'R') return CE_FRAME_CRC;

  // Per-frame CRC-16/CCITT over {FR magic, frame index, ALL panel blocks of
  // the file's frame}, the ones that are not sent included.
  uint16_t want = (uint16_t)crc_bytes[0] | ((uint16_t)crc_bytes[1] << 8);
  if (crc != want) return CE_FRAME_CRC;

  return CE_NONE;
}

uint8_t SdManager::readPatternInfo(uint16_t pattern_id, PatternMeta &out) {
  if (!mounted_) return CE_SD_NOT_PRESENT;
  if (pattern_id == 0 || pattern_id > pattern_count_) return CE_BAD_PARAM;

  char path[sizeof(pattern_dir) + pattern_name_byte_count + 1];
  snprintf(path, sizeof(path), "%s/%s", pattern_dir, names_[pattern_id - 1]);

  // Separate File handle: a metadata read must not reposition or close the
  // display's file_ (a running Mode 2/3/4 pattern seeks into it per frame).
  File f = SD.open(path, FILE_READ);
  if (!f) {
    DBG_PRINTF("[sd] info open failed: %s\n", path);
    return CE_SD_FILE_ERROR;
  }

  uint8_t hdr[pattern_header_byte_count];
  if (f.read(hdr, pattern_header_byte_count) != pattern_header_byte_count) {
    f.close();
    return CE_SD_FILE_ERROR;
  }

  // Field-level header checks shared with validateHeader() via
  // validateHeaderBytes() — deliberately NOT validateHeader() itself, which
  // mutates info_ and enforces the arena-match this controller is wired for.
  uint8_t err = validateHeaderBytes(hdr);
  if (err != CE_NONE) {
    f.close();
    return err;
  }

  uint8_t gs = hdr[10];
  out.frame_count = le16(hdr + 6);
  out.gs_val      = gs;
  out.rows        = hdr[8];
  out.cols        = hdr[9];
  // V2 header packing (g6_04-pattern-file-format.md):
  //   byte 4 bits 3-0 = arena_id high 4 bits; byte 5 bits 7-6 = arena_id low 2
  //   bits; byte 5 bits 5-0 = observer_id (both are 6-bit fields).
  out.arena_id    = (uint8_t)(((hdr[4] & 0x0F) << 2) | (hdr[5] >> 6));
  out.observer_id = (uint8_t)(hdr[5] & 0x3F);
  out.file_size   = (uint32_t)f.size();

  // range byte = last byte of frame 0's panel-0 block (per-panel/per-frame
  // value; we report frame 0, panel 0). Offset = header + "FR"+index prefix +
  // block-1.
  uint16_t block_size = (gs == 1) ? panel_block_byte_count_gs2
                                  : panel_block_byte_count_gs16;
  uint32_t range_off = (uint32_t)pattern_header_byte_count
                            + pattern_frame_prefix_byte_count
                            + block_size - 1;
  if (out.file_size <= range_off || !f.seek(range_off) ||
      f.read(&out.range, 1) != 1) {
    f.close();
    return CE_SD_FILE_ERROR;
  }

  f.close();
  DBG_PRINTF("[sd] info id=%u %s frames=%u gs=%u %ux%u arena=%u obs=%u size=%lu range=%u\n",
             (unsigned)pattern_id, path, (unsigned)out.frame_count,
             (unsigned)out.gs_val, (unsigned)out.rows, (unsigned)out.cols,
             (unsigned)out.arena_id, (unsigned)out.observer_id,
             (unsigned long)out.file_size, (unsigned)out.range);
  return CE_NONE;
}

// ---------------------------------------------------------------------------
// Manifest and in-memory list helpers
// ---------------------------------------------------------------------------

void SdManager::insertSorted(const char *name, const char *origin) {
  ++generation_;
  if (pattern_count_ >= pattern_max_count) return;
  uint16_t pos = pattern_count_;
  while (pos > 0 && strcmp(names_[pos - 1], name) > 0) {
    strcpy(names_[pos],        names_[pos - 1]);
    strcpy(origin_names_[pos], origin_names_[pos - 1]);
    --pos;
  }
  strcpy(names_[pos],        name);
  strcpy(origin_names_[pos], origin);
  ++pattern_count_;
}

void SdManager::removeAt(uint16_t pos) {
  ++generation_;
  if (pos >= pattern_count_) return;
  for (uint16_t i = pos; i + 1 < pattern_count_; ++i) {
    strcpy(names_[i],        names_[i + 1]);
    strcpy(origin_names_[i], origin_names_[i + 1]);
  }
  --pattern_count_;
}

// FLASHMEM: cold (after an upload, a delete or a purge); see scanPatterns().
FLASHMEM bool SdManager::writeManifest() {
  if (!mounted_) return false;
  // Every rewrite of the manifest files moves the generation, also one that
  // changes no pattern (deleting the staging file) or that fails halfway: a host
  // that reads a manifest in blocks (GET_PATTERN_BLOCK) must never join two
  // versions of it.
  ++generation_;

  // MANIFEST.bin: [uint16 LE count][uint32 LE timestamp=0]
  SD.remove(manifest_bin_path);
  {
    File f = SD.open(manifest_bin_path, FILE_WRITE);
    if (!f) { DBG_PRINTF("[sd] manifest.bin open failed\n"); return false; }
    uint8_t bin[6] = {
      (uint8_t)(pattern_count_),
      (uint8_t)(pattern_count_ >> 8),
      0, 0, 0, 0  // timestamp = 0 (no RTC on Teensy)
    };
    bool ok = (f.write(bin, 6) == 6);
    f.close();
    if (!ok) { SD.remove(manifest_bin_path); return false; }
  }

  // MANIFEST.txt: human-readable; no SD Drive line (Teensy doesn't know it)
  SD.remove(manifest_txt_path);
  {
    File f = SD.open(manifest_txt_path, FILE_WRITE);
    if (!f) { DBG_PRINTF("[sd] manifest.txt open failed\n"); return false; }

    // name (63) + " <- " (4) + origin (63) + "\r\n" (2) + NUL (1) = 133
    char line[133];
    bool ok = true;

    ok = ok && (f.print("Timestamp: 0\r\n") > 0);
    snprintf(line, sizeof(line), "Pattern Count: %u\r\n", (unsigned)pattern_count_);
    ok = ok && (f.print(line) > 0);
    snprintf(line, sizeof(line), "Pattern Set ID: %08X\r\n",
             (unsigned)patternSetId(names_, pattern_count_));
    ok = ok && (f.print(line) > 0);
    ok = ok && (f.print("\r\n") > 0);
    ok = ok && (f.print("Mapping:\r\n") > 0);

    for (uint16_t i = 0; i < pattern_count_ && ok; ++i) {
      int n = snprintf(line, sizeof(line), "%s <- %s\r\n",
                       names_[i], origin_names_[i]);
      ok = ok && (n > 0) &&
           (f.write((const uint8_t *)line, (size_t)n) == (size_t)n);
    }

    f.close();
    if (!ok) { SD.remove(manifest_txt_path); return false; }
  }

  DBG_PRINTF("[sd] manifest written count=%u\n", (unsigned)pattern_count_);
  return true;
}
