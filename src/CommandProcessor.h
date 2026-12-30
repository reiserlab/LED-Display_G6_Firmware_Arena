#pragma once

#include "NetworkManager.h"
#include "SerialManager.h"
#include "SpiManager.h"
#include "SdManager.h"
#include "IspController.h"
#include "PanelInventory.h"
#include "PanelIdentity.h"
#include "G6PanelProtocol.h"
#include "OperatingMode.h"
#include "commands.h"

enum class ArenaState : uint8_t {
  ALL_OFF,
  ALL_ON,
  STREAMING_FRAME,  // Mode 5 — host streams raw frames
  OPEN_LOOP,        // Mode 2 — auto-advance frames from SD at frame_rate
  SHOW_FRAME,       // Mode 3 — host-commanded frame index
  CLOSED_LOOP,      // Mode 4 — AIN0 velocity integration
  PSRAM_PLAY,       // V2 — show a panel-resident PSRAM frame (0x3A, LAB-41/42)
  ERROR_DISPLAY,    // transient "CE / NN" diagnostic glyph
};

class CommandProcessor {
 public:
  CommandProcessor(NetworkManager &net, SerialManager &serial, SpiManager &spi,
                   SdManager &sd)
      : net_(net), serial_(serial), spi_(spi), sd_(sd) {}

  void begin();
  // Fleet inventory (PanelInventory.h): presence scan now, then arm the
  // background fingerprint sweep. Run by serviceLateBootBlank() in the late
  // boot step and by a host 0xD0.
  void beginPanelInventory();
  void serviceLedScan();    // bench LED hold-current scan (src/LedScan.h); nothing in other builds
  void stopLedScanFor(const ParsedCommand &cmd);   // a bulk or stream command ends a running LED scan
  void serviceInventory();  // one fingerprint-sweep step per loop() while idle
  void serviceIdentity();   // one panel-identity read per loop() while idle (src/PanelIdentity.h)
  void initAnalogOut();  // call first in setup(): Analog Out to 0 V now, and 0 V stored as the DAC's power-on default
  void processCommand();
  void serviceDisconnects();  // PR #27 review point 5: abort a transfer whose source went away
  void serviceDisplay();
  void serviceDownload();
  void serviceUpload();
  void serviceArchive();
  void serviceAnalogIn();     // background analog-in sampler: move log samples into the telemetry ring
  void serviceI2c();          // Qwiic I2C bridge: timeouts + deferred 0xB0/0xB1 reply
  void serviceLateBootBlank();  // late boot blank + presence scan, panel_late_boot_blank_ms after reset

 private:
  NetworkManager &net_;
  SerialManager  &serial_;
  SpiManager     &spi_;
  SdManager      &sd_;

  // SPI in-system-programming driver for g6-program-panel (0xC8).
  IspController   isp_{spi_};
  PanelInventory  inventory_{isp_};  // 0xD0/0xD1; after isp_ (init order)
  PanelIdentity   identity_;         // 0xDE; filled by 0xD0 action 2 (src/PanelIdentity.h)

  // Set by processCommand() to point at whichever MessageSource (net_ or
  // serial_) originated the command being handled. Handlers send their
  // response back via this pointer so it lands on the right transport.
  MessageSource *current_source_ = nullptr;

  ArenaState state_ = ArenaState::ALL_OFF;

  // GS mode + refresh tracking.
  uint16_t block_byte_count_ = G6::block_byte_count_gs16;
  // Operating mode (OperatingMode.h; metronome builds). The row last selected
  // with SET_OPERATING_MODE; the panel display mode and the refresh rate below
  // start as that row's and may be changed one by one (0x1B, 0x16), after
  // which the mode reads back as custom.
  uint8_t  op_mode_ = OpMode::kBootMode;
#ifdef PERF_ASYNC_FRAME
  uint32_t refresh_rate_hz_  = OpMode::table[OpMode::kBootMode].refresh_hz;
#else
  uint32_t refresh_rate_hz_  = AC::constants::refresh_rate_gs16_default;
#endif
  bool     refresh_rate_explicit_ = false;  // host set via SET_REFRESH_RATE

  // Panel display mode: 0=oneshot, 1=persist, 2=triggered, 3=gated. After
  // boot: the boot operating mode's (one-shot) in metronome builds, persist in
  // the blocking builds.
  // Governs the DISP_* opcode stamped into every panel block the controller
  // synthesises or patches (SD frames, streamed frames, ALL_ON).
  // Error-glyph frames are exempt — they always use the opcode from buildErrorFrame.
#ifdef PERF_ASYNC_FRAME
  uint8_t panel_disp_mode_ = OpMode::table[OpMode::kBootMode].panel_disp_mode;
#else
  uint8_t panel_disp_mode_ = 1;
#endif

  // Frame buffer holds the current frame (streamed, SD-loaded, all-on, or
  // error glyph) including the 4-byte prefix the SPI dispatcher skips.
  uint8_t frame_buf_[AC::constants::frame_buf_byte_count_max];
  uint16_t frame_byte_count_ = 0;

  // Pattern playback state (Modes 2/3/4).
  uint16_t pattern_id_      = 0;   // 1-based; 0 = none open
  uint16_t frame_count_     = 0;   // frames in the open pattern
  uint16_t cur_frame_index_ = 0;   // 0-based
  int16_t  frame_rate_hz_   = 0;   // frame-advance rate (Mode 2); negative = reverse
  int16_t  gain_            = 0;   // Mode 4 gain, tenths of fps per volt (10 = 1 fps/V)
  // Per-trial range (issue #33, stateless redesign): declared in trial_params
  // param[11] at trial start, held here as that byte. 0 = the range byte
  // stored in the pattern flows through (default, and what messages that omit
  // the byte already mean); 1-7 = every frame this trial ships at range 0-6
  // instead (patchTrialRange in loadFrame — transmit-time only, SD data
  // untouched). It ends with the trial (endTrial(): Stop, all-off, all-on, a
  // streamed frame, a PSRAM frame, the error glyph); SET_PATTERN_ID (0x03)
  // declares no range so it clears too. Deliberately NOT a sticky global:
  // brightness always appears in the command that started the trial it
  // affects (see PR #34).
  uint8_t  trial_range_param_ = G6::trial_range_stored;
  // Range of the ALL_ON frame: the last one a host named with [02 FF range].
  uint8_t  all_on_range_    = AC::constants::all_on_range_default;
  const char *loadFailedText(const char *command);   // reply text after enterPatternMode() failed
  uint8_t  last_load_error_ = 0;   // CE code of the last loadFrame (0 = it loaded): tells TRIAL_PARAMS why a trial did not start
  uint32_t last_advance_us_ = 0;   // Mode 2 frame-advance clock
  bool     playback_rebase_  = false;  // metronome builds: set that clock from the first frame's presentation (handlePresented)
  uint32_t last_sample_us_  = 0;   // Mode 4 AIN sample clock
  uint8_t  loop_input_      = 0;   // Mode 4 input of this trial (constants.h mode4_input_*)
  uint32_t ain_loop_seq_    = 0;   // Mode 4 with the background sampler: sample count at the last step
  uint32_t ain_loop_t_us_   = 0;   // ... and that sample's time
  bool     ain_loop_synced_ = false; // ... and whether that count is valid for this trial
  float    frame_accum_     = 0.0f;// Mode 4 fractional-frame accumulator
  float    ain_filtered_v_  = 0.0f;// Mode 4 EWMA of the loop input (volts)
  bool     ain_filter_primed_ = false; // first sample seeds the EWMA (no ramp from 0 V)

  // Per-board analog-input calibration (F2; constants.h § ai_cal). EEPROM is
  // the authoritative store; the SD JSON is a write-only mirror.
  struct __attribute__((packed)) AinCalPoint {
    uint16_t raw_x16;      // mean ADC counts x 16 while the voltage was applied
    int16_t  mv;           // the true voltage at the BNC, from the meter
  };
  struct __attribute__((packed)) AinCalChannel {
    uint8_t  valid;        // 0 = none; else both points committed together and consistent,
                           // and the value is the method (ai_cal_method_*: 1 driven,
                           // 2 Analog Out + meter, 3 Analog Out commanded)
    AinCalPoint p[2];      // point A, point B
    uint16_t deadband_mv;  // Mode 4 zero band
    uint32_t unix_time;    // when the pair was committed (0 = host sent none)
  };
  struct __attribute__((packed)) AinCalRecord {
    char     magic[4];     // "AIC2"
    uint8_t  version;
    uint8_t  adc_bits;     // raw scale the points were taken at, and bit 7: Analog In 2 on ADC2 (constants.h ai_cal_adc_tag)
    AinCalChannel ch[2];
    uint16_t crc;          // crc16_ccitt_false over the bytes before this field
  };
  struct AinSampleStats { uint16_t mean_x16, sd_x16, min, max, n; };
  AinCalRecord ain_cal_{};
  AinCalPoint ain_pending_[2][2]{};   // [channel][point], sampled but not committed
  uint8_t  ain_pending_mask_[2] = {0, 0};  // bit0 point A held, bit1 point B held
  uint8_t  ain_cal_source_ = 0;       // ai_cal_source_none | ai_cal_source_eeprom
  bool     ain_cal_mirror_ok_ = false; // last save reached /config/analog_cal.json
  bool     ain_cal_one_copy_  = false; // only one of the two EEPROM copies is good
  void     ainCalDefaults();
  void     ainCalLoad();
  bool     ainCalSave();
  bool     ainCalMirrorSd();
  static const char *ainCalPairProblem(const AinCalPoint &a, const AinCalPoint &b,
                                       uint8_t method);  // nullptr = usable
  bool     ainSampleStats(uint8_t pin, AinSampleStats &out) const;   // false: a converter did not answer
  float    ainMv(uint8_t ch, int raw) const;   // calibrated mV when valid, nominal otherwise
  float    ainMvX16(uint8_t ch, float raw_x16) const;  // the same, from counts x 16 (filtered or averaged)
  void     ainConfigReply(uint8_t command_byte);       // send the 0x91 record
  uint8_t  ainFlags() const;                    // the 0xA4 flags byte (without the over-range bits)
  void     ainCalReply(uint8_t command_byte);   // send the calibration record
  uint32_t trial_end_ms_    = 0;   // trial_params (0x08) Duration auto-stop deadline; 0 = not armed
  uint32_t trial_end_us_    = 0;   // the same deadline on the micros() clock (valid while trial_end_ms_ != 0): serviceOpenLoop
  // Telemetry FRAME de-dup (Telemetry.h): transmitOnRefresh records a FRAME
  // only when the displayed index/pattern differs from the last one recorded.
  // 0xFFFF = "nothing recorded yet" (reset in enterPatternMode so the first
  // refresh of every trial is recorded even if it repeats the previous one).
  uint16_t tel_last_frame_   = 0xFFFF;
  uint16_t tel_last_pattern_ = 0xFFFF;
  // SD fast path (2026-09-13). frame_buf_is_frame_: frame_buf_ holds the frame
  // cur_frame_index_ of the open pattern, loaded by a successful loadFrame and
  // not overwritten since (every other writer of frame_buf_ — glyph, all-on,
  // dark, stream, PSRAM index — clears it). sd_cache_ok_ is the REUSE gate:
  // AO mode/LUT changes clear only that (the pixels stay valid and may still
  // be presented) so the next 0x70 re-derives the outputs. A SET_FRAME_POSITION
  // for the same index is answered without touching the SD card only when both
  // are set.
  bool     frame_buf_is_frame_ = false;
  bool     sd_cache_ok_ = false;        // reuse eligibility for the same-index skip (derived outputs current); cleared by dropFrameCache
  bool     sd_skip_same_index_ = true;  // SET_SD_DIAG bit1 clears it: every 0x70 reads (A/B arm)
  // Request→presentation instrumentation (FRAME.req_age_us / superseded).
  uint32_t last_cmd_rx_us_   = 0;      // dispatch entry of the command being handled
  uint32_t pending_req_us_   = 0;      // set by handleSetFramePosition before loadFrame
  bool     pending_req_valid_ = false;
  uint32_t frame_req_us_     = 0;      // request/decision time of the frame now in frame_buf_
  uint8_t  frame_src_flags_  = 0;      // Telemetry::kFrameFlag*
  bool     buf_presented_    = true;   // frame_buf_ content has reached the panels at least once
#ifdef PERF_ASYNC_FRAME
  // The frame open-loop playback shows next, read from the SD card ahead of
  // time (readAhead). Only the next step of that playback takes it, and only
  // for that frame of the same open file and pattern list. Every loadFrame()
  // and every other change of frame_buf_'s owner (invalidateFrameBuf) ends it:
  // no other command and no later display can show it.
  enum : uint8_t { kAheadNone = 0, kAheadReady = 1, kAheadFailed = 2 };
  uint8_t  ahead_buf_[AC::constants::frame_buf_byte_count_max];
  uint8_t  ahead_state_  = kAheadNone;
  uint16_t ahead_index_  = 0;
  uint32_t ahead_serial_ = 0;      // SdManager::openSerial() of the file it was read from
  uint16_t ahead_generation_ = 0;  // SdManager::generation() then: an upload, rename or delete changes it
  uint32_t ahead_sd_us_  = 0;      // the time that read took
#endif
  uint8_t  superseded_pending_ = 0;    // buffers replaced before any transfer since the last FRAME record (saturating)
  // Hand-over of frame_buf_ to the spread send (metronome builds,
  // transmitOnRefresh). frame_dirty_: the buffer changed since it was last
  // handed over. Each hand-over of changed content gets the next tag; sub_
  // keeps what the FRAME record of that content needs, because the buffer may
  // already hold a later frame when the send reports its first slot.
  bool     frame_dirty_      = true;
  uint32_t frame_tag_        = 0;
  struct Submitted {
    uint32_t tag = 0;
    uint16_t frame_index = 0;
    uint16_t pattern = 0;
    uint32_t sd_us = 0;
    uint32_t req_us = 0;
    uint8_t  src_flags = 0;
    bool     is_frame = false;    // an SD frame (counts as superseded when replaced unsent)
    bool     presented = false;
  } sub_;
  void noteBufferReplaced();   // frame_buf_ is about to get new content: count an unsent frame, mark dirty
  void notePresented();        // take the send's "started" report: presentation accounting + FRAME record
  void handlePresented(const SpiManager::Presented &pr);
  void noteSendStopped();      // after a disarm or Stop: count a handed-over frame that will never go out
  uint32_t open_reads_       = 0;      // readFrame calls since the pattern was opened (STATE sd_reads)

  // Digital IO roles (#135, SET_DIO_ROLE 0xAC). Ports are 1-based on the wire
  // (== the board's "Digital IO 1/2 (5V)" BNC silkscreen == 0xAA channel);
  // dio_role_[0] is port 1. Boot defaults (begin()): port 1 = out_programmable
  // driving LOW (historic bench behavior), port 2 = in_trigger — the external
  // trigger route to the panels' EINT net (U3 B→A + J30 shunt), which also
  // fixes the old boot contention where D35 stayed an output driving the EINT
  // net. SET_DIGITAL_OUT auto-promotes an `off` port to out_programmable but
  // REFUSES ports explicitly configured as in_trigger / out_debug_framescan.
  enum class DioRole : uint8_t {
    kOff = 0,             // translator B→A, our data pin hi-Z; BNC ignored
    kInTrigger = 1,       // pin config as kOff; on port 2 the BNC feeds EINT
    kOutProgrammable = 2, // translator A→B, host drives the BNC via 0xAA
    kOutFramescan = 3     // as output, gated by SpiManager per frame transfer
  };

  // SET_PATTERN_FILE (0x85) upload state (issue #16, mirroring the 0x84
  // download fix above). Streamed one ~4 KB chunk per serviceUpload() call
  // instead of blocking inside processCommand() for the whole transfer — the
  // old single-call version starved net_.serviceTcp(), serial_.serviceUsb()
  // (for the OTHER source), serviceDisplay(), and both flushResponses() for
  // as long as the upload ran, and its 30 s idle-vs-now check could misfire
  // on legitimately slow-but-still-arriving data the same way the pre-fix
  // 0x84 handler's wall-clock deadline could.
  //
  // The pending SET_PATTERN_FILE_CMD stays un-consumed (SerialManager /
  // NetworkManager hasCommand() keeps returning true) for as long as
  // ul_active_ is set, which is what keeps parseIncoming() from mistaking
  // the raw file bytes still arriving on the wire for a new framed command;
  // readBulkBytes() drains them directly. handleBulkWriteCommand()'s return
  // value (not a re-check of ul_active_ at the consume site, PR #27 review
  // point 1) tells processCommand() whether THIS call handed off; on every
  // later loop() iteration the skip-dispatch guard (ul_active_ &&
  // ul_source_ == this source) keeps the owning source out of
  // processCommand() entirely, so the return value only matters on the one
  // tick the handoff happens. A REJECTED command (wrong state, already
  // busy, bad index, SD error) is fully handled by the time it returns and
  // must be consumed right away regardless of ul_active_'s value for an
  // UNRELATED transfer on the other source, or it gets redispatched (and
  // re-rejected) every loop() iteration for as long as that transfer runs.
  // ul_phase_ tracks the post-failure phase (PR #27 review point 3): once a
  // timeout or SD-write error aborts the write, remaining wire bytes still
  // have to be read and discarded (not written) before the link is back in
  // sync, so serviceUpload() transitions kWriting -> kDraining instead of
  // finalizing on the spot. An explicit enum with an exhaustive switch in
  // serviceUpload() (rather than a bool read at two separate sites) is
  // deliberate: a bool plus an implicit-else read is exactly the shape that
  // let an earlier version of this code skip the kWriting -> kDraining
  // transition entirely, treating a first-time write-phase timeout as if
  // resync had already been attempted and failed. Draining is itself paced
  // by serviceUpload(), with its own bound, rather than the old blocking
  // drainBulkData() spin. ul_drain_deadline_ is an ABSOLUTE cap set once on
  // entering kDraining, not idle-reset like ul_deadline_: draining exists
  // purely to resync the parser, nothing is being preserved, so a host
  // trickling one byte in just under the bound forever shouldn't be able to
  // keep this phase alive indefinitely the way a genuinely slow-but-
  // progressing kWriting upload legitimately should.
  enum class UploadPhase : uint8_t { kWriting, kDraining };

  // GET_SD_ARCHIVE (0x8A) archive state (PR #27 review point 2, follow-up to
  // the issue #16 fixes above). The old handleGetSdArchive() streamed the
  // whole ZIP inline via ~8 sendRaw() calls and never checked any of their
  // return values. MessageSource::sendRaw() can now return short after a
  // 2 s stall (issue #16 fix 1) instead of blocking forever, but a caller
  // that ignores that return just keeps going, silently dropping bytes into
  // a ZIP it's already told the client is complete (status 0 sent up
  // front). serviceArchive() streams one bounded sendRaw() per loop() call
  // instead, driven the same way serviceDownload()/serviceUpload() are, and
  // aborts the whole transfer on the first short write, matching
  // serviceDownload's discipline exactly, not a new one.
  //
  // Entry collection (which files go in the ZIP, their sizes, and their
  // Local File Header offsets) stays synchronous inside handleGetSdArchive():
  // it only stats files (open+size+close), never calls sendRaw(), and isn't
  // the failure mode this fixes. Only the streaming phases below (headers,
  // file data, data descriptors, central directory, EOCD) are async.
  struct ZipEntry {
    char     zip_name[80];  // path inside ZIP (e.g. "patterns/foo.pat")
    char     sd_path[80];   // full path on SD  (e.g. "/patterns/foo.pat")
    uint32_t file_size;
    uint32_t crc32;
    uint32_t lhf_offset;    // byte offset of this entry's Local File Header
    uint8_t  name_len;
  };
  enum class ArchivePhase : uint8_t {
    kLocalHeader,     // send this entry's Local File Header + name
    kFileData,        // stream (or zero-pad) this entry's file content
    kDataDescriptor,  // send this entry's 16-byte data descriptor
    kCentralDir,      // send one central-directory record + name
    kEocd,            // send the End of Central Directory record
  };
  DioRole dio_role_[2] = { DioRole::kOff, DioRole::kOff };  // set in begin()

  // Analog output — last commanded level (mV). 0 = DAC code 0 (power-up default).
  uint16_t ao_mv_ = 0;
  bool     ao_written_ = false;   // a DAC write succeeded since boot: Stop must be able to zero it
  uint8_t  ao_boot_status_ = 0;  // ao_boot_* bits from initAnalogOut(); 0xA1 reply byte 2

  // AO mode (#135, SET_AO_MODE 0xA3). 0 = programmable (0xA0 levels + 0xA2
  // LUT — today's behavior); 1 = frame_number: the DAC tracks the SD-pattern
  // frame index, normalized 0 V = frame 0 .. 5 V = last frame (updated in
  // loadFrame, Modes 2/3/4). 0xA0/0xA2 are refused while in frame_number.
  uint8_t ao_mode_ = 0;

  // AO LUT playback (LAB-82). mode 0 = frame-locked (advances with cur_frame_index_);
  // mode 1 = time-based (steps at ao_lut_step_hz_, max 1000 Hz).
  // ao_lut_len_ == 0 means the LUT is inactive. Send SET_AO_VOLTAGE (0xA0) to stop.
  static constexpr uint16_t kAoLutMaxLen = 4096;
  uint16_t ao_lut_[kAoLutMaxLen];
  uint16_t ao_lut_len_     = 0;
  uint8_t  ao_lut_mode_    = 0;
  uint16_t ao_lut_step_hz_ = 0;
  uint16_t ao_lut_idx_     = 0;
  uint32_t ao_lut_last_us_ = 0;

  // Error display.
  uint32_t error_until_ms_ = 0;

  // GET_PATTERN_FILE (0x84) download state (issue #16, fix 2). Streamed one
  // ~4 KB chunk per serviceDownload() call (driven from loop(), like
  // serviceDisplay()) instead of blocking inside processCommand() for the
  // whole file — the old single-call version starved net_.serviceTcp(),
  // serial_.serviceUsb(), serviceDisplay(), and both flushResponses() for
  // as long as the download ran. dl_deadline_ is idle-based (fix 3): it
  // resets on every successfully drained chunk rather than being set once
  // for the whole transfer, so a slow-but-still-progressing host doesn't
  // trip the 60 s ceiling. A short return from sendRaw() (fix 1) — the host
  // has stopped draining — aborts the transfer immediately rather than
  // waiting out the idle deadline.
  static constexpr uint32_t kDownloadIdleTimeoutMs = 60000UL;
  File           dl_file_;
  MessageSource *dl_source_    = nullptr;
  uint16_t       dl_idx_       = 0;  // 1-based pattern index being downloaded (PR #27 review point 8)
  uint32_t       dl_remaining_ = 0;
  uint32_t       dl_deadline_  = 0;
  bool           dl_active_    = false;
  // GET_PATTERN_BLOCK (0x8C): the file of the last block read stays open, so a
  // host that reads a file block by block does not pay an open per block. Any
  // other command closes it (processCommand), and so does kBlockIdleMs without
  // a block request (serviceDownload), so the handle never outlives the read.
  static constexpr uint8_t  kBlockHeaderBytes = 12;  // file size u32, offset u32, pattern-list generation u16, index u16
  static constexpr uint8_t  kBlockMaxBytes    = 184; // + header = 196 B, the largest payload of one reply frame (RESP_BUF_SIZE 200)
  static constexpr uint32_t kBlockIdleMs   = 2000UL;
  // Indexes from here up are the manifest files in the card's root, not patterns:
  // +0 MANIFEST.bin, +1 MANIFEST.txt (the order the 0x8A archive stores them in).
  // The pattern list holds at most 256 files, so the two ranges never meet.
  static constexpr uint16_t kBlockRootFileBase  = 0xFF00;
  static constexpr uint16_t kBlockRootFileCount = 2;
  File           blk_file_;
  uint16_t       blk_idx_      = 0;
  uint32_t       blk_deadline_ = 0;
  bool           blk_open_     = false;
  static constexpr uint32_t kUploadIdleTimeoutMs  = 30000UL;
  static constexpr uint32_t kUploadDrainTimeoutMs = 5000UL;
  File           ul_file_;
  MessageSource *ul_source_        = nullptr;
  uint16_t       ul_idx_           = 0;
  uint32_t       ul_remaining_     = 0;
  uint32_t       ul_total_         = 0;
  uint32_t       ul_deadline_      = 0;   // kWriting: idle-reset
  uint32_t       ul_drain_deadline_ = 0;  // kDraining: absolute, set once
  uint32_t       ul_start_ms_      = 0;
  bool           ul_active_        = false;
  UploadPhase    ul_phase_         = UploadPhase::kWriting;
  uint8_t        ul_fail_status_   = 0;
  char           ul_fail_msg_[40] = {};
  char           ul_path_[AC::constants::pattern_name_byte_count + 16] = {};
  static constexpr uint16_t kArchiveMaxEntries    = 258;    // 2 manifest + up to 256 patterns
  static constexpr uint32_t kArchiveIdleTimeoutMs = 60000UL;  // matches serviceDownload's ceiling
  // The archive index, about 44 KB. It is a static member so that it can sit in
  // RAM2 (DMAMEM, see CommandProcessor.cpp) and not in RAM1, where it cost
  // stack space. RAM2 is not zeroed at start: handleGetSdArchive() writes every
  // field of an entry before serviceArchive() reads it.
  static ZipEntry ar_entries_[kArchiveMaxEntries];
  uint16_t       ar_entry_count_ = 0;
  uint16_t       ar_entry_idx_   = 0;   // which entry the LFH/data/DD/CD phases act on
  ArchivePhase   ar_phase_       = ArchivePhase::kLocalHeader;
  File           ar_file_;              // open SD file for ar_entries_[ar_entry_idx_], kFileData only
  uint32_t       ar_file_remaining_ = 0; // bytes of the current entry's data not yet streamed
  uint32_t       ar_crc_            = 0; // running CRC-32 (pre-finalize) for the current entry
  uint32_t       ar_cd_offset_      = 0; // byte offset of the Central Directory (== end of entries)
  uint32_t       ar_cd_size_        = 0; // total Central Directory byte count
  MessageSource *ar_source_         = nullptr;
  uint32_t       ar_deadline_       = 0;
  bool           ar_active_         = false;

  // Handlers.
  void handleBinaryCommand(const ParsedCommand &cmd);
  void handleStreamCommand(const ParsedCommand &cmd);
  void handleTrialParams(const ParsedCommand &cmd);
  void handleSetFramePosition(const ParsedCommand &cmd);
  void handleGetControllerInfo();
#ifdef PERF_ASYNC_FRAME
  void operatingModeReply(uint8_t command_byte);       // 0x1E / reply of 0x1D
  void metronomeReply(uint8_t command_byte);           // 0x95 / reply of 0x94
  void handleGetAnalogSamples(const uint8_t *args, uint8_t claimed_len);  // 0x97
#endif
  void handleGetPanelReplyStats(uint8_t command_byte, bool one_panel, uint8_t panel_number);  // 0xD4 / reply of 0xD5 (src/PanelReply.h)
  void handleGetHealth();                                // get-health (0xCA) — O(1), no SD I/O (issue #50)
  void handleGetFirmwareVersion();                       // get-firmware-version (0xCB) — compiled-in git identity (src/Version.h)
  void handleSetTelemetry(const ParsedCommand &cmd);     // set-telemetry (0xA8) — events on/off (src/Telemetry.h); bits 5/6 = watchdog starve/off (Health.h)
  void handleGetCrashReport();                           // get-crashreport (0xCC) — raw 128 B PJRC CrashReport region, not cleared
  void handleGetSdInfo();                                // get-sd-info (0xCD) — card CID/CSD identity + volume geometry, O(1)
  void handleSetSdDiag(const ParsedCommand &cmd);        // set-sd-diag (0xCE) — bench A/B switches (legacy seek / no same-index skip)
  uint8_t sdDiagFlags() const;
  void handleGetTelemetryBlock(const ParsedCommand &cmd);// get-telemetry-block (0xA9) — ack cursor + framed chunk of ring records
  void handleDisplayPsramIndex(const ParsedCommand &cmd);
  bool handleBulkWriteCommand(const ParsedCommand &cmd);  // true = handed off to serviceUpload; caller must not consume yet
  void handleGetSdArchive();
  bool handleSetFirmwareFile(const ParsedCommand &cmd);  // set-firmware-file (0xE0); always false, fully synchronous
  void handleGetFirmwareInfo();                          // get-firmware-info (0xE3)
  void handleProgramPanel(const ParsedCommand &cmd);     // g6-program-panel (0xC8) — SPI ISP
  void handleVerifyPanel(const ParsedCommand &cmd);      // g6-verify-panel (0xC9) — CRC running app flash
  void handlePanelInventoryScan(uint8_t action);  // panel-inventory-scan (0xD0)
  void handleGetPanelInventory(uint8_t first);     // get-panel-inventory (0xD1)
  void sendDio34Pwm(uint8_t command_byte);  // 0x93 reply, also sent by 0x92 (src/DioPair.h "PWM")
  void handleGetPanelTail(uint8_t command_byte, bool one_panel, uint8_t panel_number);  // 0xD8 (src/PanelReply.h "REPLY TAIL")
  void handleGetPanelDiag(uint8_t panel_number);   // 0xD6: diagnostics record of one panel
  void handleGetPanelBankWindows(uint8_t panel_number, uint8_t page);  // 0xDC: one page of one panel's table record
  void handleSetPanelRecord(uint8_t command_byte, const uint8_t *args, uint8_t trig_flags);  // 0xDF Triggered table (trig_flags = trigger edge), 0xD9 panel label: args = first, last, action, 8 data bytes
  void startIdentitySweep();                                // arm PanelIdentity over the panels that answered
  void handleSetPanelBankWindows(const uint8_t *args);      // 0xDD: args = first, last, action, mode, 8 window bytes
  bool panelQueryAllowed(uint8_t command_byte);             // display stopped, no fingerprint sweep
  void sendInventoryPage(uint8_t echo_cmd, uint8_t first);
  void drainBulkData(uint32_t remaining_bytes);
  // Qwiic I2C bridge (0xB0/0xB1): a request started in QwiicBus whose reply
  // serviceI2c() still owes. i2c_source_ goes null if that client disconnects.
  bool           i2c_pending_  = false;
  MessageSource *i2c_source_   = nullptr;
  uint8_t        i2c_cmd_      = 0;
  uint32_t       i2c_t_rx_us_  = 0;
  uint8_t        i2c_req_[8]   = {};   // first request bytes, for the telemetry CMD record
  uint8_t        i2c_req_len_  = 0;
  void deferI2cReply(uint8_t cmd, uint32_t t_rx_us, const uint8_t *req, uint8_t req_len);

  void abortArchive();  // serviceArchive() teardown on a stalled/timed-out 0x8A stream
  void endDownload();   // serviceDownload() teardown: completion, timeout, error, or stall
  void endBlockRead();  // close the file a 0x8C block read left open
  void abortUpload();   // serviceUpload() teardown for a disconnected owning source

  // State transitions.
  void endTrial();
  void enterAllOff();
 public:
  // Boot: push a dark frame so panels that HELD a stimulus through a watchdog /
  // software reset go dark with the controller's ALL_OFF state (persistent panels
  // keep their last frame; a power-on starts dark anyway, so this is harmless then).
  void blankPanelsAtBoot() { enterAllOff(); }
  bool     late_boot_blank_pending_ = true;
  uint8_t  late_boot_tries_         = 0;
  uint32_t late_boot_due_ms_        = AC::constants::panel_late_boot_blank_ms;
 private:
  bool outputsOff();   // Stop: Analog Out 0 V, Digital IO 1-4 low, PWM off; false = Analog Out write failed
  bool enterAllOn();
  bool enterStreamingFrame(uint16_t block_byte_count);
  bool enterPatternMode(ArenaState mode, uint16_t pattern_id,
                        int16_t frame_rate_hz, int16_t gain,
                        uint16_t init_frame, uint16_t duration_ticks);
  void showError(uint8_t code);

  // Per-mode service helpers.
  void transmitOnRefresh();
  void serviceTrialTimer();  // trial_params (0x08) Duration auto-stop
  void serviceOpenLoop();
  void serviceClosedLoop();
  // false on SD/CRC error (shows glyph). playback_step: the call is a step of
  // open-loop playback, the only one that may take the frame read ahead.
  bool loadFrame(uint16_t frame_index, bool playback_step = false);
  // One SD frame read with its accounting (health counters, STATE sd_reads,
  // sd_slow). t_sd: the time the read took, in microseconds. ahead: a read
  // ahead of time; when it fails it leaves an sd_slow record whatever it took,
  // because no error display follows it.
  uint8_t readFrameCounted(uint16_t frame_index, uint8_t *dest, size_t dest_cap, uint32_t &t_sd, bool ahead = false);
#ifdef PERF_ASYNC_FRAME
  void readAhead(uint32_t period_us);    // open-loop playback: the next frame, before it is due
  uint32_t playbackLeadUs() const;       // the playback clock's lead on the frame boundaries
#endif
  void flushOpenReads();                 // STATE(sd_reads) for the pattern being left
  void invalidateFrameBuf();             // buffer ownership changes: drop SD validity + provenance, count an unpresented frame
  void dropFrameCache();                 // outputs derived in loadFrame changed (AO mode/LUT): drop cache reuse only, keep provenance

  // Helpers.
  void fillFrameBufferAllOn(uint16_t block_byte_count);
  void fillFrameBufferDark();             // all-pixels-off Persistent frame (for all-off/stop)
  void buildPsramFrame(uint16_t index, uint8_t range);  // fill frame_buf_ with V2 index + range blocks
  uint32_t defaultRefreshFor(uint16_t block_byte_count) const;
  bool writeDacMv(uint16_t mv);           // MCP4725 write, 0-5000 mV; false = I²C error
  bool readDac(uint8_t r[5]);             // MCP4725 5-byte read (status, DAC register, EEPROM); false = short read
  bool applyAoLut(uint16_t idx);          // write ao_lut_[idx % ao_lut_len_] to DAC; false = I²C error
  void applyDioRole(uint8_t port, DioRole role);  // 1-based port; safe pin-transition ordering
  const char *dioRoleName(DioRole role) const;    // for error payloads / debug prints
  uint8_t dispOpcodeFor(bool gs16) const; // pick DISP_* opcode for panel_disp_mode_ × gs level
  void    patchDispMode();                // rewrite block[1]+parity in every panel block in frame_buf_
  void    patchTrialRange();              // rewrite last byte+parity of every v1 block (no-op when the trial names no range)
  bool    frameHasBadRange() const;       // a v1 block in frame_buf_ has a range byte above G6::range_max

  // Is 1-based pattern idx the target of an active download or upload? (PR
  // #27 review point 8.) Used to refuse a mutation that would race the
  // SAME file a transfer already has open, without blocking mutations to
  // unrelated indices. Doesn't check ar_active_: an archive tolerates its
  // target file being deleted mid-stream already (zero-pads and keeps
  // going, same fallback as a file that never existed), so there's no
  // narrower-than-"any archive running" check worth adding for it.
  bool patternBusy(uint16_t idx) const {
    return (dl_active_ && dl_idx_ == idx) || (ul_active_ && ul_idx_ == idx);
  }
};
