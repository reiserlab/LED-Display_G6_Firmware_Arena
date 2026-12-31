#pragma once

#include <Arduino.h>
#include <SD.h>
#include "constants.h"
#include "PatternFit.h"

// SD-card pattern backend for Modes 2/3/4.
//
// Patterns live in `/patterns/*.pat` on the Teensy 4.1's built-in SD slot
// (SDIO, BUILTIN_SDCARD). Files use the v2 G6PT format documented in
// g6_04-pattern-file-format.md:
//
//   Header (18 B): "G6PT" | [V|A_hi] | [A_lo|Obs6] | FrameCount(LE16)
//                  | RowCount | ColCount | gs_val | PanelMask(6 B)
//                  | CRC-8/AUTOSAR
//   Frame:         "FR" | FrameIndex(LE16) | PanelBlock[0..N-1] | CRC-16/CCITT
//
// Patterns are sorted alphabetically and addressed by a 1-based pattern ID
// (matches the G4.1 baseline convention). The reader validates the header
// CRC-8 on open and the per-frame CRC-16 on each frame read; on mismatch it
// returns a ControllerError code so the caller can surface an error display.
class SdManager {
 public:
  struct PatternInfo {
    uint16_t frame_count = 0;
    uint8_t  row_count   = 0;
    uint8_t  col_count   = 0;
    uint8_t  gs_val      = 0;   // 1 = GS2, 2 = GS16
    uint16_t block_size  = 0;   // 53 (GS2) or 203 (GS16)
    uint16_t num_panels  = 0;   // row_count * col_count: the panels of the FILE's frames
    uint16_t sent_panels = 0;   // the panels the controller drives (active rows x columns): the first
                                // sent_panels blocks of a frame are sent, the others skipped (PatternFit.h)
    uint32_t frame_size  = 0;   // prefix + blocks + CRC-16 trailer, of the file (seeks use it)
  };

  // Lightweight header metadata for GET_PATTERN_INFO (0x88) — filled by
  // readPatternInfo() without opening the display's file_ handle.
  struct PatternMeta {
    uint16_t frame_count = 0;
    uint8_t  gs_val      = 0;   // 1 = GS2, 2 = GS16
    uint8_t  rows        = 0;   // RowCount
    uint8_t  cols        = 0;   // ColCount
    uint8_t  arena_id    = 0;   // 6-bit V2 Arena ID
    uint8_t  observer_id = 0;   // 6-bit V2 Observer ID (host metadata only)
    uint32_t file_size   = 0;   // file.size()
    uint8_t  range       = 0;   // frame 0, panel 0: last byte of the panel block (the range byte)
  };

  // Mount the SD card. Returns true on success; safe to call when no card is
  // present (returns false, leaves available() == false).
  bool begin();
  bool available() const { return mounted_; }

  // SdFat's cached last card error (GET_HEALTH 0xCA, issue #50). Reads the
  // driver's stored code — no SD I/O. 0 = no error. card() is null only if
  // SD.begin() never got as far as creating the SDIO driver.
  uint8_t cardErrorCode() const {
    SdCard *c = SD.sdfs.card();
    return c ? c->errorCode() : 0;
  }
  uint32_t cardErrorData() const {
    SdCard *c = SD.sdfs.card();
    return c ? c->errorData() : 0;
  }

  // Number of *.pat files discovered in /patterns (after begin()).
  uint16_t patternCount() const { return pattern_count_; }
  // Changes whenever a pattern index may name other bytes than before: a file
  // added, deleted, renamed or rewritten, a rescan, a format. A host that reads
  // a file in several requests (0x8C) compares it across them.
  uint16_t generation() const { return generation_; }
  void     bumpGeneration() { ++generation_; }

  // Return the filename for the given 1-based pattern ID (same convention as
  // openPattern). Returns nullptr if pattern_id is 0 or > patternCount().
  const char* patternName(uint16_t pattern_id) const;

  // Return the origin name for the given 1-based pattern ID. Origin is set to
  // the first name assigned when pattern.temp was renamed (0x83 idx=0); preserved
  // across subsequent renames. For files present at boot, origin == name.
  const char* patternOrigin(uint16_t pattern_id) const;

  // Re-scan /patterns and rebuild the sorted name list. Call after any file
  // rename, addition, or deletion. Origins are reset to filenames (no history).
  void rescan();

  // Delete the pattern at the given 1-based pattern_id (0 = pattern.temp).
  // Returns CE_NONE on success, CE_BAD_PARAM if idx out of range,
  // CE_SD_FILE_ERROR on delete failure, CE_MANIFEST_WRITE_ERROR if manifest
  // write fails after a successful delete.
  uint8_t deletePattern(uint16_t pattern_id);

  // Format the SD card (purge-memory, 0x8F): wipes the entire filesystem,
  // not just /patterns -- also destroys /firmware/panel.bin and the
  // manifests. Rewrites a fresh empty manifest afterward; /patterns and
  // /firmware are NOT recreated here (SET_PATTERN_FILE_CMD/SET_FIRMWARE_FILE_CMD
  // create them lazily on next write).
  // Returns CE_NONE, CE_SD_NOT_PRESENT, CE_SD_FORMAT_ERROR, or
  // CE_MANIFEST_WRITE_ERROR.
  uint8_t purgeMemory();

  // Rename the pattern at the given 1-based pattern_id (0 = pattern.temp) to
  // new_name (bare filename, no directory prefix).
  // On success, sets *new_idx_out to the new 1-based sorted index and returns
  // CE_NONE. Returns CE_BAD_PARAM, CE_SD_FILE_ERROR, or CE_MANIFEST_WRITE_ERROR.
  uint8_t renamePattern(uint16_t pattern_id, const char* new_name, uint16_t* new_idx_out);

  // Open and validate the pattern with the given 1-based ID. Returns
  // AC::constants::CE_NONE on success, or a ControllerError code on failure.
  // On success info() describes the open pattern.
  //
  // SD fast path (2026-09-13): the file is held as an SdFat FsFile (not the
  // Teensy File wrapper) and contiguousRange() is called once after the header
  // validates. For a contiguous file that sets FILE_FLAG_CONTIGUOUS, which makes
  // every later seekSet() arithmetic — the Mode-3 random-access path used to
  // re-walk the FAT chain from the first cluster on every backward seek
  // (FatFile::seekSet), an extra FAT-sector read whenever the chain spans more
  // than one FAT sector. A fragmented file keeps today's behaviour; contiguous()
  // reports which, and enterPatternMode logs it (STATE sd_layout).
  uint8_t openPattern(uint16_t pattern_id);
  const PatternInfo &info() const { return info_; }
  bool patternOpen() const { return file_open_; }
  // Counts the pattern files opened since the start. A frame read ahead of time
  // (CommandProcessor, open-loop playback) is used only when the file it came
  // from is still the open one.
  uint32_t openSerial() const { return open_serial_; }
  // Rows and columns of the last pattern header openPattern() looked at: what
  // a CE_ARENA_MISMATCH refusal names (0 x 0 before any header was read).
  uint8_t lastHeaderRows() const { return refused_rows_; }
  uint8_t lastHeaderCols() const { return refused_cols_; }
  // The file an upload replaces is moved to its path + replaced_suffix until the new one is in
  // its place (FileUpload::commit()). What a restart or a failed rename left of that is settled
  // here: the old file comes back when nothing, or an empty file, is at `path`, else it is deleted.
  // True: it came back.
  // SdFat's rename writes the new name first and takes the old one away after it, so a cut between
  // the two leaves one file under two names. Deleting one would free the data of both: the second
  // name is moved out of the way instead (upload_same_path).
  static bool settleReplaced(const char *path);
  static constexpr size_t path_byte_count_max = sizeof(AC::constants::pattern_dir) + AC::constants::pattern_name_byte_count
                                                + sizeof(AC::constants::replaced_suffix);
  // Close the open pattern so the next openPattern() re-reads and re-validates
  // the header (the active-rows setting changed, ArenaRows.h).
  void closePattern() { if (file_open_) { file_.close(); file_open_ = false; } contiguous_ = false; }
  bool contiguous() const { return contiguous_; }
  // Bench A/B (SET_SD_DIAG 0xCE bit0): skip contiguousRange() at the next open so
  // the file keeps SdFat's FAT-chain-walking seek — the pre-2026-09-13 behaviour.
  void setLegacySeek(bool on) { legacy_seek_ = on; }
  bool legacySeek() const { return legacy_seek_; }            // requested (next open)
  bool appliedLegacySeek() const { return applied_legacy_seek_; }  // in force for the OPEN file

  // Volume geometry for the sd_layout record / GET_SD_INFO (0xCD). 0 when unmounted.
  uint8_t  fatType() const;            // 12 / 16 / 32, 64 = exFAT
  uint32_t sectorsPerCluster() const;
  uint32_t bytesPerCluster() const;

  // Per-phase timing of the most recent readFrame() (µs): seek, body read,
  // CRC-trailer read. Lets loadFrame attribute a slow read to the SD
  // transaction that stalled instead of the whole call.
  uint32_t lastSeekUs() const { return last_seek_us_; }
  uint32_t lastBodyUs() const { return last_body_us_; }
  uint32_t lastTailUs() const { return last_tail_us_; }

  // Card identity for GET_SD_INFO (0xCD). SdFat caches CID/CSD at mount, so
  // this is O(1) with no card traffic. Returns false when no card is mounted.
  struct CardInfo {
    uint8_t  card_type   = 0;   // SdFat type(): 0 none, 1 SD1, 2 SD2, 3 SDHC/SDXC
    uint8_t  fat_type    = 0;
    uint32_t sectors     = 0;   // capacity in 512 B sectors (CSD)
    uint32_t bytes_per_cluster = 0;
    uint8_t  cid[16]     = {};  // raw CID register (MID, OID, PNM, PRV, PSN, MDT, CRC)
    bool     cid_valid   = false;
    bool     csd_valid   = false;
  };
  bool cardInfo(CardInfo &out) const;

  // Read the given 0-based frame of the open pattern into `dest`, laid out as
  // [4-byte "FR"+index prefix][panel blocks] — exactly what
  // SpiManager::transferFrame expects. Validates FR magic and the per-frame
  // CRC-16. Returns CE_NONE on success or a ControllerError code.
  uint8_t readFrame(uint16_t frame_index, uint8_t *dest, size_t dest_cap);

  // Read header metadata for the given 1-based pattern ID into `out`, without
  // touching the display's open file_/info_ state (uses a separate File handle,
  // so it is safe to call while a pattern is playing). Validates the header
  // (magic/version/CRC-8, non-zero frame count, gs — see validateHeaderBytes)
  // and reads the first frame's panel-0 range byte.
  // Returns CE_NONE on success or a ControllerError code. Backs GET_PATTERN_INFO
  // (0x88) — a cheap preview without reading the whole file.
  uint8_t readPatternInfo(uint16_t pattern_id, PatternMeta &out);

 private:
  bool     mounted_       = false;
  uint16_t pattern_count_ = 0;
  uint16_t generation_    = 1;
  uint16_t open_generation_ = 0;   // generation_ when file_ was opened: the ID names that file only while they are equal

  // Sorted basenames (without directory). Re-open by prepending pattern_dir.
  char names_[AC::constants::pattern_max_count]
             [AC::constants::pattern_name_byte_count];

  // Origin name parallel to names_[]. Set to the first name assigned when
  // pattern.temp was renamed (0x83 idx=0); preserved across subsequent renames.
  // For files present at boot, origin equals the filename.
  char origin_names_[AC::constants::pattern_max_count]
                    [AC::constants::pattern_name_byte_count];

  FsFile   file_;              // SdFat handle (not the Teensy File wrapper): contiguousRange/seekSet
  bool     file_open_ = false;
  uint32_t open_serial_ = 0;   // openSerial()
  bool     contiguous_ = false;  // FILE_FLAG_CONTIGUOUS set by contiguousRange() at open
  bool     legacy_seek_ = false; // diag request: do not call contiguousRange() at the next open
  bool     applied_legacy_seek_ = false;  // what the currently open file was opened with
  uint16_t open_id_   = 0;
  uint32_t last_seek_us_ = 0, last_body_us_ = 0, last_tail_us_ = 0;
  uint8_t  refused_rows_ = 0, refused_cols_ = 0;   // see lastHeaderRows()
  PatternInfo info_;

  void scanPatterns();
  // Field-level header checks shared by validateHeader() and
  // readPatternInfo(): magic, format version, CRC-8, frame_count != 0,
  // gs ∈ {1,2}. Pure — touches no member state and enforces no arena match.
  static uint8_t validateHeaderBytes(const uint8_t *hdr);
  uint8_t validateHeader(const uint8_t *hdr);
  bool writeManifest();
  void insertSorted(const char *name, const char *origin);
  void removeAt(uint16_t pos);
};
