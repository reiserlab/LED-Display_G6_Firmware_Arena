#pragma once
#include <Arduino.h>
#include <SPI.h>

// Runtime gate for DEBUG_SERIAL diagnostics (defined in main.cpp). A host flips
// it with the SET_DIAG_OUTPUT (0xC3) command: web-serial mutes diagnostics on
// connect for a clean command/response channel; the CIPO capture scripts turn
// them back on. Declared in all builds so the command handler is uniform; only
// read in DEBUG_SERIAL builds.
extern volatile bool g_dbg_on;

// Define DEBUG_SERIAL to enable the DBG_PRINTF diagnostics. When undefined, all
// debug prints and their formatting are compiled out.
//
// Each print is one frame of the host link with request number 0
// (FrameLink.h, kKindDebugText), so it cannot be mixed up with a reply. It is
// sent only when g_dbg_on is set AND the USB buffers have room for all of it: a
// slow or absent reader can never block the control loop, the line is dropped.
// A newline at the end is not sent; text over debug_text_byte_count_max is cut.
#ifdef DEBUG_SERIAL
  void debugPrintf(const char *format, ...) __attribute__((format(printf, 1, 2)));  // BootDiag.h
  #define DBG_PRINTF(...) do { if (g_dbg_on) debugPrintf(__VA_ARGS__); } while (0)
#else
  #define DBG_PRINTF(...) ((void)0)
#endif

namespace AC {
namespace constants {

// -----------------------------------------------------------------------------
// G6 panel geometry — 20x20 pixels per panel. Row/col counts are per-board
// (selected by the same -DARENA_HW_* build flag as ArenaConfig.h) since the
// panel grid size is a hardware property, not a protocol one.
// -----------------------------------------------------------------------------

constexpr uint8_t panel_pixel_count_per_row = 20;
constexpr uint8_t panel_pixel_count_per_col = 20;
constexpr uint16_t panel_pixel_count
    = (uint16_t)panel_pixel_count_per_row * panel_pixel_count_per_col;  // 400

// Board id: the board this firmware was BUILT for (the -DARENA_HW_* flag, and
// -DARENA_10_10_V2), reported in GET_OPERATING_MODE (0x1E) byte 15. It is not
// read from the hardware: a build flashed on the wrong board reports the
// build's board. 0 is never sent (a host shows "board not reported"). Values
// are wire protocol: add new boards at the end, never renumber.
constexpr uint8_t board_id_10_10    = 1;   // arena_10-10 v1.1.7
constexpr uint8_t board_id_10_10_v2 = 2;   // arena_10-10 v2 (USB-C power input, Qwiic jack)
constexpr uint8_t board_id_10_14    = 3;   // arena_10-14
constexpr uint8_t board_id_12_18    = 4;   // arena_12-18
constexpr uint8_t board_id_2_10     = 5;   // G6_2x10: arena_10-10 board with 2 rows populated

#if defined(ARENA_HW_10_10)
constexpr uint8_t panel_count_per_frame_row = 4;   // G6_4x10 arena (arena_10-10)
constexpr uint8_t panel_count_per_frame_col = 10;
#ifdef ARENA_10_10_V2
constexpr bool    qwiic_present = true;            // arena_10-10 v2: Qwiic/STEMMA QT jack on Wire1 (D16/D17), as on the 10-14
constexpr uint8_t board_id = board_id_10_10_v2;
#else
constexpr bool    qwiic_present = false;           // no Qwiic/STEMMA QT jack on arena_10-10 v1.1.7
constexpr uint8_t board_id = board_id_10_10;
#endif
#elif defined(ARENA_HW_10_14)
constexpr uint8_t panel_count_per_frame_row = 4;   // G6_4x10 arena (arena_10-14)
constexpr uint8_t panel_count_per_frame_col = 10;
constexpr bool    qwiic_present = true;            // J2 Qwiic/STEMMA QT jack (arena_10-14), same pins as arena_12-18
constexpr uint8_t board_id = board_id_10_14;
#elif defined(ARENA_HW_12_18)
constexpr uint8_t panel_count_per_frame_row = 4;   // G6_4x12 arena (arena_12-18)
constexpr uint8_t panel_count_per_frame_col = 12;
constexpr bool    qwiic_present = true;            // J2 Qwiic/STEMMA QT jack (arena_12-18 v1.0)
constexpr uint8_t board_id = board_id_12_18;
#elif defined(ARENA_HW_2_10)
constexpr uint8_t panel_count_per_frame_row = 2;   // G6_2x10 arena — the CSHL course controllers
constexpr uint8_t panel_count_per_frame_col = 10;
constexpr bool    qwiic_present = false;           // no Qwiic/STEMMA QT jack on the 2x10 board
constexpr uint8_t board_id = board_id_2_10;
#else
#error "Define ARENA_HW_10_10, ARENA_HW_10_14, ARENA_HW_12_18 or ARENA_HW_2_10 in build_flags (see platformio.ini)"
#endif

constexpr uint8_t panel_count_per_frame
    = panel_count_per_frame_row * panel_count_per_frame_col;

// G6 v1 panel-block sizes (header + cmd + pixel data + range byte).
constexpr uint16_t panel_block_byte_count_gs2  = 53;
constexpr uint16_t panel_block_byte_count_gs16 = 203;

// Stream frame layout: 4-byte frame prefix ("FR" + 16-bit LE frame index)
// followed by 40 panel blocks in row-major panel order.
constexpr uint16_t stream_frame_prefix_byte_count = 4;
constexpr uint16_t stream_frame_byte_count_gs2
    = stream_frame_prefix_byte_count + panel_count_per_frame * panel_block_byte_count_gs2;   // 2124
constexpr uint16_t stream_frame_byte_count_gs16
    = stream_frame_prefix_byte_count + panel_count_per_frame * panel_block_byte_count_gs16;  // 8124

// Largest frame buffer we hold for SPI dispatch (= GS16 payload).
constexpr uint16_t frame_buf_byte_count_max = stream_frame_byte_count_gs16;

// -----------------------------------------------------------------------------
// SPI configuration — G6 v1 panel protocol mandates SPI MODE3 (CPOL=1, CPHA=1).
// Clock per panel firmware default upper bound (g6_01-panel-protocol.md §SPI framing).
// -----------------------------------------------------------------------------

constexpr uint32_t spi_clock_speed = 25'000'000;

// setup() blanks the panels at boot; loop() repeats the blank once this long
// after reset (only while the display is still ALL_OFF). A reset can hand the
// panels on one CS line a malformed message, which makes them show a PE glyph
// and drop everything, the setup() blanks included, for their 3 s error window
// (panel ERROR_DISPLAY_DURATION_US); without the repeat they stay lit.
constexpr uint32_t panel_late_boot_blank_ms = 3500;
// The boot panel-inventory scan runs right after that late blank; if it finds
// panels absent, blank + rescan once more this much later. A display the host
// started before either step cancels it: the host owns the inventory from
// then on (0xD0 when idle), because a deferred scan would land in the
// display's first inter-trial ALL_OFF and delay the next trial by up to
// ~2.4 s (48 absent panels). 0xD1 reports presence_valid clear meanwhile.
constexpr uint32_t panel_boot_inventory_retry_ms = 4000;

constexpr uint8_t  spi_bit_order   = MSBFIRST;
constexpr uint8_t  spi_data_mode   = SPI_MODE3;

// CIPO readback realignment (DEBUG_SERIAL diagnostic only).
// The buffered, wired-OR MISO return path has a fixed round-trip delay. Above
// ~20 MHz that delay exceeds one bit, so the captured confirmation comes back
// right-shifted by exactly one bit (e.g. 01 30 62 reads as 00 98 31). Shifting
// the captured stream left by this many bits recovers it. The slip is 0 at low
// clocks and metastable (uncorrectable) around 10 MHz, so this is gated to the
// high-speed path. See Generation 6/arena-hardware-bug.md.
constexpr uint8_t cipo_realign_left_bits = (spi_clock_speed >= 20'000'000) ? 1 : 0;

// CS-to-SCK setup and SCK-to-CS hold delays, expressed as SCK-period counts
// and converted to nanoseconds against the current spi_clock_speed. Both
// scale automatically when spi_clock_speed changes, preserving the bit-edge
// margin we want at the panel's SPI peripheral. Rationale:
//   - cs_setup: PL022 peripheral needs CS asserted ~1-2 SCK periods before the
//     first clock edge so its TX shift register can load bit 0.
//   - cs_hold:  panel firmware's polling loop breaks on cs_pin HIGH without
//     draining the RX FIFO; ~25 SCK periods gives plenty of time for the
//     PL022 to shift the final byte into the FIFO and for the peripheral loop
//     to read it before CS rises.
constexpr uint32_t cs_setup_sck_periods = 2;
constexpr uint32_t cs_hold_sck_periods  = 25;
constexpr uint32_t cs_setup_delay_ns
    = (uint32_t)((1'000'000'000ULL * cs_setup_sck_periods) / spi_clock_speed);
constexpr uint32_t cs_hold_delay_ns
    = (uint32_t)((1'000'000'000ULL * cs_hold_sck_periods)  / spi_clock_speed);

// Minimum SCK-to-CS hold for SHORT frame blocks (the 4- and 5-byte PSRAM index
// blocks). The panel finds a transaction by polling its chip-select level
// from one core; a 5-byte block at 25 MHz holds the line low for under 3 us,
// and a panel that is away from that loop for longer never sees the pulse
// and appends the next block to this one: a 10-byte message, PE03, a 3 s
// error glyph (arena bench 2026-12-13: about one glyph per 8000 blocks at
// 25 MHz, on every panel). A 53- or 203-byte block is low for 17 us or 65 us
// and does not show it. 0 = no extra hold.
#ifndef CS_HOLD_SHORT_BLOCK_NS
#define CS_HOLD_SHORT_BLOCK_NS 50000
#endif
constexpr uint32_t cs_hold_short_block_ns = CS_HOLD_SHORT_BLOCK_NS;
constexpr uint16_t cs_hold_short_block_max_bytes = 8;

// Panel power-up settle delay: how long SpiManager::begin() waits, before
// touching the SPI peripherals or any CS line, so panel-side supplies have
// time to come up. Closes the electrical issue where the controller starts
// driving CS (and bringing up SPI/SCK) before an unpowered/still-rising panel
// is ready for it, putting the panel into an undefined state (bench
// workaround to date has been cutting a power trace). 500 ms is a starting
// value, not a measured minimum -- bench-verify against the panel's own
// power-on time (see the boot-sequence test plan) and adjust.
constexpr uint32_t panel_power_settle_ms = 500;

// Boot-time panel presence sweep (IspController::checkPanelPresent): poll
// cadence and per-panel ceiling for the one-shot COMM_CHECK liveness probe
// run once at startup across every panel_count_per_frame index. Deliberately
// much shorter than kAlivePollMs/kAliveTimeoutMs (IspController.h), which
// waits out a panel's post-OTA reboot -- here a missing/unpopulated panel
// should cost this sweep only tens of ms, not seconds, so 40+ absent panels
// still finish in about a second. Starting values; bench-tune if the sweep
// either misses populated panels or runs longer than desired.
constexpr uint32_t panel_boot_scan_poll_ms    = 5;
constexpr uint32_t panel_boot_scan_timeout_ms = 50;

// Panel firmware fingerprint length when the SD card has no reference image
// (/firmware/panel.bin): CRC only this prefix of each panel's app flash. Kept
// well under every panel image seen to date (~96-130 KB), so the range is a
// subset of what g6-verify-panel already CRCs and never runs past the end of
// the installed image into stale flash. A prefix CRC is one-sided evidence:
// differing CRCs prove different firmware, equal CRCs only suggest the same.
// With a reference image present the full image length is used instead.
constexpr uint32_t panel_fingerprint_prefix_bytes = 64UL * 1024UL;

// Two SPI buses (B0 = Teensy SPI, B1 = Teensy SPI1).
constexpr uint8_t region_count_per_frame = 2;
constexpr uint8_t region_cipo_pins[region_count_per_frame] = { 12, 1 };

// -----------------------------------------------------------------------------
// Display refresh defaults — G6 has no SWITCH_GRAYSCALE command; the mode is
// inferred from the streamed payload size (2124 = GS2, 8124 = GS16). Refresh
// rates are host-overridable via SET_REFRESH_RATE.
// -----------------------------------------------------------------------------

#if defined(ARENA_HW_2_10)
// G6_2x10: inherited from the G4.1-ArenaSlim baseline — the values the CSHL
// course controllers were bench-tested at (Mode-3 reliability stack, 2026-09).
constexpr uint32_t refresh_rate_gs16_default = 300;
constexpr uint32_t refresh_rate_gs2_default  = 1000;
#else
constexpr uint32_t refresh_rate_gs16_default = 400;
constexpr uint32_t refresh_rate_gs2_default  = 1200;
#endif

// -----------------------------------------------------------------------------
// The metronome (src/Metronome.h): the one timer of the non-blocking builds.
// Frames, panel sends and analog conversions all happen on its ticks. The
// rate is this ONE build constant, 8 kHz, and this is the only place it is
// set (fixed 2026-12-21; a 12 kHz build was tried on the bench and dropped:
// 40 panels do not fit at 400 frames/s). It must be a whole number of ticks
// per millisecond (checked in Metronome.h).
// -----------------------------------------------------------------------------
#ifdef METRONOME_HZ
#error "-DMETRONOME_HZ is no longer read: the metronome rate is fixed (metronome_hz below)"
#endif
constexpr uint32_t metronome_hz = 8000;
// Reply records of the mode and metronome commands (commands.h 0x1E, 0x95, 0x97).
// Version 2 (2026-12-21): the two-mode table. In version 1, which was never
// flashed on a controller, mode 1 was Dim and 2P imaging was 3: a host must
// not read a version 1 record with the version 2 table.
constexpr uint8_t  operating_mode_reply_version    = 2;
constexpr uint8_t  operating_mode_reply_byte_count = 16;
constexpr uint8_t  metronome_reply_version         = 1;
constexpr uint8_t  metronome_reply_byte_count      = 52;
constexpr uint8_t  analog_samples_reply_version    = 1;
constexpr uint8_t  analog_samples_header_byte_count = 11;
constexpr uint8_t  analog_sample_byte_count        = 7;
constexpr uint8_t  analog_samples_max_per_reply    = 26;   // 11 + 26 x 7 = 193 bytes, under the 255-byte reply

// -----------------------------------------------------------------------------
// Host link (FrameLink.h): the largest N of each kind of frame. N counts the
// opcode and what follows it, without the check sum.
// -----------------------------------------------------------------------------

constexpr uint16_t upload_chunk_byte_count_max = 4096;   // file bytes in one UPLOAD_CHUNK (0x89) and in one block read (0x8C)
constexpr uint16_t command_byte_count_max       = 1 + frame_buf_byte_count_max;   // a 16-level stream frame of all panels
constexpr uint8_t  short_command_byte_count_max = 255;   // every command but STREAM_FRAME and UPLOAD_CHUNK: what the length byte of the handlers' form holds (an Analog Out table of 124 points, an I2C write of 251 bytes)
constexpr uint16_t reply_payload_byte_count_max = 12 + upload_chunk_byte_count_max;   // behind the status byte: a full block read
static_assert(1 + 4 + upload_chunk_byte_count_max <= command_byte_count_max, "an upload chunk must fit the receive buffer");

// Every reply but the block read's stays below this: 3 + payload. The number
// is the reply buffer of the link before 2026-12-31; the record sizes and page
// lengths that hosts know come from it.
constexpr uint16_t byte_count_per_response_max = 200;

constexpr int debug_text_byte_count_max = 160;   // DBG_PRINTF: longest text of one frame

// -----------------------------------------------------------------------------
// Controller identity — get-controller-info (0xC2).
// Response payload is {version_byte, capability_bitmap} (g6_03 § 5).
// -----------------------------------------------------------------------------

constexpr uint8_t controller_info_version = 1;  // G6 controller protocol v1
// Capability bitmap: bit0 g6_mode (always 1 for any G6 controller),
// bit1 v2_local_storage, bit2 mode_1_tsi, bit3 v3_triggered, bit4 v3_gated,
// bit5 io_ext (extended I/O command set: SET_DIO_ROLE 0xAC / GET_DIO_ROLE
// 0xAD / SET_AO_MODE 0xA3 / GET_ANALOG_IN 0xA4 — lets hosts detect the
// #135 rig-I/O roles by capability instead of firmware-version guessing),
// bit6 ai_cal (per-board analog-input calibration: GET_ANALOG_IN_RAW 0xA5 /
// SET_ANALOG_CAL 0xA6 / GET_ANALOG_CAL 0xA7, record in EEPROM).
// bit7 health (GET_HEALTH 0xCA: read-only loop/SD/SPI/USB telemetry + the
// reset-surviving breadcrumb, issue #50; also gates GET_FIRMWARE_VERSION
// 0xCB — same build introduced both, and older firmware flashes a CE 01
// glyph on any unknown opcode, so hosts must not probe 0xCB blind). This byte
// is FULL: the telemetry ring (SET_TELEMETRY 0xA8 / GET_TELEMETRY_BLOCK 0xA9,
// Telemetry.h) is advertised by GET_FIRMWARE_VERSION (0xCB) flags bit 2
// instead — hosts gate 0xA8 on that — and new command families go in the
// 0xC2 feature bitmap after the MAC (g6_03-controller.md).
// Advertises g6_mode + v2_local_storage + io_ext + ai_cal + health.
constexpr uint8_t controller_capability_bitmap = 0xE3;

// Feature bitmap, appended to the 0xC2 reply after the MAC as
// [controller_feature_byte_count, features[0..N)]; bit k = feature k, LSB of
// features[0] first (g6_03 § 0xC2). The capability byte above is full, so new
// command families are advertised here only. Bits are never reused.
constexpr uint8_t controller_feature_byte_count = 4;
constexpr uint8_t feature_bit_panel_inventory = 0;  // 0xD0/0xD1 panel inventory
constexpr uint8_t feature_bit_qwiic_i2c       = 1;  // 0xB0/0xB1, only on builds with the jack
constexpr uint8_t feature_bit_ai_sampler      = 2;  // 0x90/0x91 background analog-in sampling + logging (AinSampler.h)
constexpr uint8_t feature_bit_panel_reply_check = 3;  // 0xD4/0xD5 panel reply check (PanelReply.h)
constexpr uint8_t feature_bit_mode4_input     = 4;  // trial-params param[12]: Mode 4 loop input (Analog In 1, or 1 minus 2)
constexpr uint8_t feature_bit_psram_range     = 5;  // 0x3A takes [index u16, range u8] (issue #40). Without this bit
                                                    // the firmware accepts the same 3 bytes and IGNORES the last one.
constexpr uint8_t feature_bit_panel_diag      = 6;  // 0xD6 panel diagnostics query (one panel)
constexpr uint8_t feature_bit_ai_cal_short_span = 7;  // 0xA6 commit takes a method byte: Analog Out loopback
                                                      // calibration over a short span (ai_cal_method_*)
constexpr uint8_t feature_bit_panel_tail      = 8;  // panel reply tail decoded and logged (PanelTail.h): 0xD8 reads the
                                                    // latest values, 0xD5 takes an optional third byte (log period)
constexpr uint8_t feature_bit_dio34_pwm       = 9;  // 0x92/0x93 PWM on Digital IO 3/4 (DioPair.h); 0x93 flags bit0 says
                                                    // whether THIS board has the ports
constexpr uint8_t feature_bit_panel_bank_windows = 10;  // 0xDC/0xDD read and set the panels' bank-window table
                                                        // (panel firmware with commands 0x05/0x06)
constexpr uint8_t feature_bit_panel_identity  = 11;  // 0xDE panel identity sweep (0xD0 action 2), 0xDC pages 1 and 2,
                                                     // 0xDF Triggered table, 0xD9 panel label (panel commands 0x06 pages, 0x07, 0x08)
constexpr uint8_t feature_bit_boot_scan_flag  = 12;  // 0xD0/0xD1 flags bit 0x20 reports the pending boot panel scan
constexpr uint8_t feature_bit_pattern_block_read = 13;  // 0x8C reads a pattern file, or a manifest file (idx 0xFF00, 0xFF01), in small framed blocks
constexpr uint8_t feature_bit_range_byte      = 14;  // the last byte of every display command is a brightness range 0..G6::range_max
                                                     // (G6PanelProtocol.h), never a duty: 0xFF takes an optional range, 0x08 param[11]
                                                     // is 0 = stored / 1..7 = range 0..6, 0x88 has a flags byte, 0x32 and 0x3A refuse a
                                                     // larger byte, 0xDF takes a trigger-edge flags byte, 0x30 turns every output off
constexpr uint8_t feature_bit_modes_metronome = 15;  // operating modes 0x1D/0x1E (OperatingMode.h), metronome counters
                                                     // 0x94/0x95, 1 kHz samples 0x97 (Metronome.h): non-blocking builds
constexpr uint8_t feature_bit_power_input     = 16;  // this build has the power input: 0x9A/0x9B (PowerInput.h)
constexpr uint8_t feature_bit_larger_pattern  = 17;  // an SD pattern with the build's columns and MORE rows than the active rows is
                                                     // played: rows 1..active are sent, the others skipped (PatternFit.h); 0x88 still
                                                     // reports the file's rows; a refusal for the size names both sizes
constexpr uint8_t feature_bit_led_scan        = 18;  // LED scan 0xDA/0xDB (LedScan.h): the supply current of every LED, one at a
                                                     // time. Only builds for a board with the supply current monitor (arena_10-10
                                                     // v2). Without this bit both opcodes are unknown commands
constexpr uint8_t feature_bit_panel_raw       = 19;  // 0xD7: one raw message to one panel, with an optional read
constexpr uint8_t feature_bit_framed_link     = 20;  // host link in frames with a check sum and a request number (FrameLink.h), files in
                                                     // chunks (0x87-0x8D), link counters 0x9C. A host that can read this bit speaks it
#ifdef PERF_ASYNC_FRAME
constexpr bool modes_metronome_present = true;
#else
constexpr bool modes_metronome_present = false;
#endif
#if defined(ARENA_HW_10_10) && defined(ARENA_10_10_V2) && !defined(POWER_INPUT_OFF)
constexpr bool power_input_present = true;
#else
constexpr bool power_input_present = false;
#endif
// The flag is named for its bench origin; it compiles in the raw panel message
// and, on a board with the supply current monitor, the LED scan (LedScan.h).
#ifdef BENCH_PANEL_RAW
constexpr bool panel_raw_present = true;
#else
constexpr bool panel_raw_present = false;
#endif
constexpr bool led_scan_present = panel_raw_present && power_input_present;   // = LED_SCAN_ENABLED (LedScan.h),
                                                                               // tied by static_asserts in CommandProcessor.cpp
constexpr uint32_t controller_feature_bitmap = (1u << feature_bit_panel_inventory) |
                                               (qwiic_present ? (1u << feature_bit_qwiic_i2c) : 0u) |
                                               (1u << feature_bit_ai_sampler) |
                                               (1u << feature_bit_mode4_input) |
                                               (1u << feature_bit_panel_reply_check) |
                                               (1u << feature_bit_psram_range) |
                                               (1u << feature_bit_panel_diag) |
                                               (1u << feature_bit_ai_cal_short_span) |
                                               (1u << feature_bit_panel_tail) |
                                               (1u << feature_bit_dio34_pwm) |
                                               (1u << feature_bit_panel_bank_windows) |
                                               (1u << feature_bit_panel_identity) |
                                               (1u << feature_bit_boot_scan_flag) |
                                               (1u << feature_bit_pattern_block_read) |
                                               (1u << feature_bit_range_byte) |
                                               (modes_metronome_present ? (1u << feature_bit_modes_metronome) : 0u) |
                                               (power_input_present ? (1u << feature_bit_power_input) : 0u) |
                                               (1u << feature_bit_larger_pattern) |
                                               (led_scan_present ? (1u << feature_bit_led_scan) : 0u) |
                                               (panel_raw_present ? (1u << feature_bit_panel_raw) : 0u) |
                                               (1u << feature_bit_framed_link);

// -----------------------------------------------------------------------------
// SD pattern backend — Modes 2/3/4 load .pat files from the built-in SD slot.
// File format per g6_04-pattern-file-format.md (v2 18-byte G6PT header).
// -----------------------------------------------------------------------------

constexpr char     pattern_dir[]                    = "/patterns";
constexpr char     pattern_temp_name[]              = "pattern.temp";  // staging file in /patterns
constexpr char     manifest_bin_path[]              = "/MANIFEST.bin";
constexpr char     manifest_txt_path[]              = "/MANIFEST.txt";

// Panel firmware image for SPI in-system programming (g6_03 § Panel firmware
// update). A single image is held at a time; the trailing 32-byte footer is
// {magic[8], version[16], image_crc32(u32 LE), image_size(u32 LE)}.
constexpr char     upload_temp_path[]               = "/upload.tmp";   // an upload (0x87-0x8D) until its commit
constexpr char     upload_same_path[]               = "/upload.same";  // + a digit: a second name of a file's data, after a rename cut short
constexpr char     replaced_suffix[]                = ".upload-old";   // the file it replaces, beside it, during the commit
constexpr char     firmware_dir[]                   = "/firmware";
constexpr char     firmware_path[]                  = "/firmware/panel.bin";
constexpr uint8_t  firmware_footer_byte_count       = 32;
constexpr uint8_t  pattern_info_flag_old_file       = 0x01;  // GET_PATTERN_INFO flags: the stored range byte is above G6::range_max
constexpr uint16_t pattern_max_count                = 256;   // listing capacity
constexpr uint8_t  pattern_name_byte_count          = 64;    // incl. NUL
constexpr uint8_t  pattern_header_byte_count        = 18;
constexpr uint8_t  pattern_frame_prefix_byte_count  = 4;     // "FR" + index16
constexpr uint8_t  pattern_frame_crc_byte_count     = 2;     // CRC-16 trailer
constexpr uint8_t  pattern_format_version           = 2;     // v2 header
constexpr uint8_t  arena_panel_count_max            = 48;    // 6-byte panel mask

// -----------------------------------------------------------------------------
// Display modes (trial-params "mode" byte, G4-compatible).
//   2 = Open Loop      (auto-advance frames at frame_rate)
//   3 = Show Frame     (host-commanded frame index via set-frame-position)
//   4 = Closed Loop    (AIN0 velocity integration)
//   5 = Streaming      (host streams raw frames; the 0x32 path)
// -----------------------------------------------------------------------------

constexpr uint8_t display_mode_open_loop   = 2;
constexpr uint8_t display_mode_show_frame   = 3;
constexpr uint8_t display_mode_closed_loop = 4;
constexpr uint8_t display_mode_streaming   = 5;

// -----------------------------------------------------------------------------
// Mode 4 closed-loop velocity — samples AIN0 (Teensy D14, BNC "Analog In 1") at 500 Hz.
//
//   fps = V_ain * gain / mode4_gain_counts_per_fps_per_volt   (= V * gain / 10)
//
// The trial-params `gain` (signed int16) is in tenths of a frame per second
// per volt (decided 2026-12-13; this replaces the G3 convention of
// 2026-09-07, in which gain 10 meant 100 fps/V). gain 10 = 1 fps/V,
// gain 100 = 10 fps/V, gain 1000 = 100 fps/V (the old G3 "unity"). The range
// is 0.1 to 3276.7 fps/V in 0.1 fps/V steps, so both a slow drift from a
// ±10 V signal and a fast pattern from a ±1 V signal are reachable. Negative
// gain reverses the coupling. The SD frame path limits the frame rate the
// display can follow — pick the gain for the pattern's frame count and the
// expected signal amplitude.
// -----------------------------------------------------------------------------

// Digital outputs — bidirectional 5 V via SN74LVC1T45 level translators.
// DIR pin HIGH = A→B (Teensy drives BNC); LOW = B→A (BNC drives Teensy).
// main.cpp's setup() drives both DIR pins LOW first thing (the boards have no
// pull-down on them); CommandProcessor::begin() then applies the boot roles:
// port 1 out_programmable (output driving LOW), port 2 in_trigger (input).
constexpr uint8_t do1_data_pin = 37;  // DO1 BNC J3 data  (D37, Teensy pad 29, via U2)
constexpr uint8_t do1_dir_pin  = 36;  // DO1 U2 direction (D36, Teensy pad 28)
constexpr uint8_t do2_data_pin = 35;  // DO2 BNC J4 data  (D35, Teensy pad 27, via U3)
constexpr uint8_t do2_dir_pin  = 34;  // DO2 U3 direction (D34, Teensy pad 26)

// Analog BNC connector designators differ per board (from the KiCad netlists):
//                  Analog Out   Analog In 1 (D14)   Analog In 2 (D15)
//   arena_10-10    J27          J29                 J28      (v1.1.7 and v2r1)
//   arena_10-14    J29          J30                 J31      (v1.0)
// Code and docs name the BNCs by their silkscreen label, not the designator.
// Analog Out level that Stop (0x30) sets: the ONE place that says what "off"
// means for Analog Out. 0 V, decided 2026-12-21: no off level per rig.
constexpr uint16_t stop_analog_out_mv   = 0;
constexpr uint8_t  mcp4725_i2c_addr     = 0x60;   // "Analog Out" DAC on Wire (A0 strapped to GND)
constexpr uint8_t  mcp4725_cmd_write_dac_eeprom = 0x60;  // C2:C0 = 011, PD1:PD0 = 00 (same value as the address, different meaning)
constexpr uint32_t mcp4725_eeprom_write_timeout_ms = 100;  // datasheet: 25 ms typical, 50 ms maximum
constexpr uint8_t  mcp4725_boot_zero_attempts = 3;         // write 0 + read back, at boot
// Boot status byte, reported in the GET_AO_VOLTAGE (0xA1) reply (byte 2).
// A healthy board reads 0x87 (default was already 0 V) or 0x9B (stored on this boot).
constexpr uint8_t  ao_boot_dac_answered          = 0x01;  // the MCP4725 answered a read
constexpr uint8_t  ao_boot_live_zero_verified    = 0x02;  // output register read back as 0 V, normal mode
constexpr uint8_t  ao_boot_eeprom_was_zero       = 0x04;  // power-on default already 0 V; nothing stored
constexpr uint8_t  ao_boot_eeprom_write_tried    = 0x08;  // default was not 0 V; a store was started
constexpr uint8_t  ao_boot_eeprom_write_verified = 0x10;  // the store finished and read back as 0 V
constexpr uint8_t  ao_boot_ran                   = 0x80;  // initAnalogOut() ran. Older firmware sends a 2-byte reply with no status byte.
constexpr uint8_t  mode4_ain_pin        = 14;     // AIN0 / Teensy D14 — BNC "Analog In 1 (±10V)"
constexpr uint8_t  ain2_pin             = 15;     // AIN1 / Teensy D15 — BNC "Analog In 2 (±10V)" (g6_03: experimenter-available)
constexpr uint32_t mode4_sample_rate_hz = 500;
// ADC configuration (CommandProcessor::begin). The Teensy 4.1 ADC does 8/10/12
// bits with hardware averaging of 4/8/16/32 samples; 12-bit + 16x averaging
// gives ~4.9 mV/LSB of BNC input (was 19.6 mV at the 10-bit default) at ~40 µs
// per read — fine for two channels at 500 Hz. Calibration numbers (F2) are
// recorded against THIS raw scale; changing it invalidates them.
constexpr uint8_t  adc_resolution_bits   = 12;
constexpr uint8_t  adc_averaging         = 16;
constexpr uint16_t adc_full_scale_counts = (1u << adc_resolution_bits) - 1;  // 4095
constexpr float    adc_ref_volts         = 3.3f;
// Bipolar BNC input range that the OPA2277 front-end maps onto the ADC span
// (midscale = 0 V). Nominal; per-board offset/scale calibration is F2 (0xA5–0xA7).
// The real circuit is V_adc = (V_in + 10 V)/6, so this nominal scale reads about
// +100 mV and +1 % high on an ideal board; the calibration removes it.
// NOTE: boards without the stage-2 resistor rework (LAB-209) saturate above 0 V.
constexpr float    mode4_ain_input_range_volts = 10.0f;
// Gain scale (see above: gain is in tenths of fps per volt) and the Mode 4
// input smoother: an EWMA with this weight on the new sample (G3 used
// 0.6 prev + 0.4 new at a 400 Hz update) so a single noisy read cannot step a
// frame.
constexpr float    mode4_gain_counts_per_fps_per_volt = 10.0f;
constexpr float    mode4_ain_filter_alpha   = 0.4f;
// With the background sampler running (AinSampler.h, 1 kHz) the loop takes
// every second sample: 500 Hz, as without it.
constexpr uint32_t mode4_sampler_decimation = 2;
// Mode 4 loop input, trial-params param[12] (absent = 0):
//   fps = V_loop * gain / 10, with V_loop = Analog In 1, or Analog In 1 - Analog In 2.
constexpr uint8_t  mode4_input_ain1            = 0;
constexpr uint8_t  mode4_input_ain1_minus_ain2 = 1;
// GET_ANALOG_IN (0xA4) reply: [ain1 int16 LE mV][ain2 int16 LE mV][flags u8].
// The flags byte was appended in F1; pre-F1 hosts read only the first 4 bytes.
constexpr uint8_t  ain_flag_ch1_calibrated = 0x01;  // F2: per-board cal applied to ch 1
constexpr uint8_t  ain_flag_ch2_calibrated = 0x02;  // F2: per-board cal applied to ch 2
constexpr uint8_t  ain_flag_12bit          = 0x04;  // raw scale is 12-bit (adc_resolution_bits)
constexpr uint8_t  ain_flag_ch1_over_range = 0x08;  // this read of ch 1 is at an end of the ADC range (clipped)
constexpr uint8_t  ain_flag_ch2_over_range = 0x10;  // same for ch 2
constexpr uint16_t ain_over_range_guard_counts = 32;  // "at an end" = within this many counts of 0 or full scale (a clipped input reads a few counts short of it)

// -----------------------------------------------------------------------------
// Per-board analog-input calibration (F2, analog-input-plan § 3;
// docs/analog-calibration.md). Two DRIVEN points per channel: a known voltage is
// applied to the BNC, measured with a meter, and sent with the sample action;
// the controller stores (mean raw counts, true mV) for each. Calibrated
// mV = mv0 + (raw - raw0) * (mv1 - mv0) / (raw1 - raw0).
// An open input cannot be a point: the front end gives V_adc = (V_in + 10 V)/6,
// so the open input (+10 V through the pull-up) is above the 3.3 V ADC full
// scale and clips. The usable input range is about -10 V .. +9.8 V.
// The record lives in Teensy EEPROM (authoritative: it is a property of THIS
// board + Teensy pair, the Teensy's 3.3 V rail being the ADC reference) and is
// mirrored as JSON to the SD card for inspection / provenance; the mirror is
// never read back. Recorded against the 12-bit raw scale (adc_bits is stored
// and checked on load).
// -----------------------------------------------------------------------------
// EEPROM map: 0..15 hold the active-rows record (ArenaRows.cpp, two copies at
// 0 and 8); the calibration record is at 64 with a second copy at 128.
constexpr int      ai_cal_eeprom_addr         = 64;
constexpr int      ai_cal_eeprom_addr_b       = 128;
constexpr uint8_t  ai_cal_record_version      = 2;      // "AIC2": two driven points
// The record's adc_bits byte. Bits 0 to 6: the raw scale the points were
// taken at (12). Bit 7: the points of Analog In 2 were taken on ADC2. The
// metronome builds sample Analog In 2 on ADC2 (from 2026-12-22); every other
// build, and every build before, reads it on ADC1. The two converters differ
// by a few counts (bench, arena_10-10 v2, 2026-12-29: 0.6 to 1.3 counts, 3 to
// 6 mV at the BNC), and the nominal scale is some 100 to 150 mV off. So a
// build that loads a record whose Analog In 2 points were taken on the other
// converter KEEPS them in force and marks them: 0xA7 flags bit 6, "repeat
// the calibration of Analog In 2" (ai_cal_flag_ch2_repeat). The byte stays
// as stored, in memory and through every save, for as long as those points
// are in the record: a commit or a clear of Analog In 2 sets it to this
// build's value, and so does a load that finds no valid Analog In 2 points.
// A build from before this bit sees another raw scale in a record with the
// bit set and drops the points of both inputs. On the wire (0xA7) the byte
// is the raw scale alone; the SD mirror names the converter (ch2_converter).
constexpr uint8_t  ai_cal_adc_bits_mask       = 0x7F;
constexpr uint8_t  ai_cal_ch2_on_adc2_bit     = 0x80;
#ifdef PERF_ASYNC_FRAME
constexpr uint8_t  ai_cal_adc_tag             = adc_resolution_bits | ai_cal_ch2_on_adc2_bit;
#else
constexpr uint8_t  ai_cal_adc_tag             = adc_resolution_bits;
#endif
// What a build with tag `tag` does with the points of a stored record whose
// byte is `stored`.
enum : uint8_t { ai_cal_points_keep = 0, ai_cal_points_ch2_other_converter = 1, ai_cal_points_drop_all = 2 };
constexpr uint8_t ai_cal_points_action(uint8_t stored, uint8_t tag) {
  return (stored & ai_cal_adc_bits_mask) != (tag & ai_cal_adc_bits_mask) ? ai_cal_points_drop_all
       : stored != tag                                                   ? ai_cal_points_ch2_other_converter
                                                                         : ai_cal_points_keep;
}
// The Analog In 2 points in force were taken on the other converter: `byte`
// is the record's byte in memory, `ch2_valid` whether that input has points.
constexpr bool ai_cal_ch2_repeat(uint8_t byte, uint8_t tag, bool ch2_valid) {
  return ch2_valid && ai_cal_points_action(byte, tag) == ai_cal_points_ch2_other_converter;
}
// The byte a save stores. `ch2_new`: this save commits or clears Analog In 2,
// so its points are this build's own, or gone. A save for anything else (a
// deadband, Analog In 1) must not turn old Analog In 2 points into points of
// this build's converter: the mark would be lost and the offset would stay.
constexpr uint8_t ai_cal_byte_to_save(uint8_t byte, uint8_t tag, bool ch2_valid, bool ch2_new) {
  return (ch2_new || !ai_cal_ch2_repeat(byte, tag, ch2_valid)) ? tag : byte;
}
static_assert(ai_cal_points_action(12, 12) == ai_cal_points_keep &&
              ai_cal_points_action(0x8C, 0x8C) == ai_cal_points_keep,
              "a record of the same kind of build keeps its points");
static_assert(ai_cal_points_action(12, 0x8C) == ai_cal_points_ch2_other_converter &&
              ai_cal_points_action(0x8C, 12) == ai_cal_points_ch2_other_converter,
              "Analog In 2 points taken on the other converter are told apart, in both directions");
static_assert(ai_cal_ch2_repeat(12, 0x8C, true) && ai_cal_ch2_repeat(0x8C, 12, true) &&
              !ai_cal_ch2_repeat(12, 0x8C, false) && !ai_cal_ch2_repeat(0x8C, 0x8C, true) &&
              !ai_cal_ch2_repeat(12, 12, true),
              "the mark needs valid Analog In 2 points from the other converter");
static_assert(ai_cal_byte_to_save(12, 0x8C, true, false) == 12 &&       // deadband or Analog In 1: the mark stays
              ai_cal_byte_to_save(12, 0x8C, true, true) == 0x8C &&      // Analog In 2 committed on this converter
              ai_cal_byte_to_save(12, 0x8C, false, true) == 0x8C &&     // Analog In 2 cleared
              ai_cal_byte_to_save(12, 0x8C, false, false) == 0x8C &&    // no Analog In 2 points: nothing to mark
              ai_cal_byte_to_save(0x8C, 0x8C, true, false) == 0x8C &&
              ai_cal_byte_to_save(0x8C, 12, true, false) == 0x8C,       // the other direction (a blocking build)
              "a save keeps the stored converter of Analog In 2 points it did not replace");
static_assert(ai_cal_points_action(10, 0x8C) == ai_cal_points_drop_all &&
              ai_cal_points_action(0x8A, 12) == ai_cal_points_drop_all &&
              ai_cal_points_action(10, 12) == ai_cal_points_drop_all,
              "another raw scale drops the points of both inputs");
static_assert((adc_resolution_bits & ai_cal_ch2_on_adc2_bit) == 0, "the raw scale must fit bits 0 to 6");
// One calibration point = ai_cal_sample_count conversions spread evenly over
// ai_cal_sample_window_us (200 ms = a whole number of 50 Hz and 60 Hz cycles).
constexpr uint16_t ai_cal_sample_count        = 1024;
constexpr uint32_t ai_cal_sample_window_us    = 200000;
// A point is refused when any conversion lies within this many counts of
// either end of the ADC range (about 0.3 V of input): its mean would be biased.
constexpr uint16_t ai_cal_clip_guard_counts   = 64;
// Commit checks on the pair of points (refused, nothing stored, otherwise).
// The commit names how the points were made (the "method"); it is stored in
// the channel's `valid` byte, so the record says how far to trust it.
//   1 driven:        a supply on the BNC, meter reading typed (the default)
//   2 ao_meter:      Analog Out looped into the input, meter reading typed
//   3 ao_commanded:  Analog Out looped in, the commanded value taken as true.
//                    Approximate: the DAC reference is the 5 V panel rail, so the
//                    output reads about 1.7 % high with panels dark and the
//                    stored gain comes out that much low (docs/analog-calibration.md).
// Analog Out spans 0..5 V only, so methods 2 and 3 accept a shorter span.
constexpr uint8_t  ai_cal_method_driven       = 1;
constexpr uint8_t  ai_cal_method_ao_meter     = 2;
constexpr uint8_t  ai_cal_method_ao_commanded = 3;
constexpr char     ai_cal_bad_method_text[] =
    "method must be 1 (driven), 2 (Analog Out, meter) or 3 (Analog Out, commanded)";
constexpr int32_t  ai_cal_min_span_mv         = 8000;   // method 1: |mv1 - mv0| at least this
constexpr int32_t  ai_cal_short_span_mv       = 3000;   // methods 2 and 3
// Nominal transfer of the circuit: raw = (V_in + 10 V)/6 / 3.3 V * 4095.
constexpr float    ai_cal_nominal_mv_per_count = 19800.0f / 4095.0f;          // 4.835
constexpr float    ai_cal_nominal_zero_counts  = 10000.0f / 19800.0f * 4095.0f;  // 2068.2
constexpr float    ai_cal_gain_tolerance      = 0.03f;  // methods 1 and 2: gain within +/-3 % of nominal
constexpr float    ai_cal_gain_tolerance_commanded = 0.05f;  // method 3: +/-5 % (covers the DAC's rail error)
constexpr float    ai_cal_zero_tolerance_mv   = 300.0f; // 0 V within +/-300 mV of nominal
constexpr uint16_t ai_cal_deadband_default_mv = 20;     // Mode 4: |v| below this → 0 fps
constexpr uint16_t ai_cal_deadband_max_mv     = 2000;
constexpr char     ai_cal_sd_dir[]  = "/config";
constexpr char     ai_cal_sd_path[] = "/config/analog_cal.json";
// SET_ANALOG_CAL (0xA6) actions: [len A6 ch action args].
constexpr uint8_t  ai_cal_action_sample_a     = 0;      // [mv i16 LE] sample now as point A; held in RAM
constexpr uint8_t  ai_cal_action_sample_b     = 1;      // [mv i16 LE] sample now as point B; held in RAM
constexpr uint8_t  ai_cal_action_set_deadband = 2;      // [mv u16 LE] stored at once
constexpr uint8_t  ai_cal_action_commit       = 3;      // ([unix time u32 LE] ([method])) check the pair, store it.
                                                        // The method byte needs the time before it (0 = no time);
                                                        // absent = 1. Firmware without feature bit 7 ignores it.
constexpr uint8_t  ai_cal_action_discard      = 4;      // forget the points held in RAM
constexpr uint8_t  ai_cal_action_clear        = 0xFF;   // forget this channel's stored points
// Sample reply (12 B): [ch][point 0|1][mean x16 u16][sd x16 u16][min u16][max u16][n u16].
// "x16" = counts times 16, so the mean keeps a sub-count fraction.
constexpr uint8_t  ai_cal_sample_reply_byte_count = 12;
// GET_ANALOG_CAL reply, also sent for every other accepted SET action (34 B):
// [version][adc_bits][source][flags] then per channel (15 B)
// [valid][raw_a x16 u16][mv_a i16][raw_b x16 u16][mv_b i16][deadband_mv u16][unix time u32].
// flags: bit0 SD mirror written, bit1/bit2 ch1 point A/B held in RAM, bit3/bit4 ch2,
// bit5 only one of the two EEPROM copies is good (set the deadband again to rewrite both),
// bit6 the Analog In 2 points in force were taken on the other converter than this build
// samples that input with: repeat the calibration of Analog In 2 (3 to 6 mV off on the one board measured).
constexpr uint8_t  ai_cal_reply_byte_count = 34;
// GET_ANALOG_IN_CONFIG (0x91) reply, little-endian:
// [ver][active_mask][sample_hz u16][log_hz u16][flags][samples u32][missed u32][log_lost u32][isr_max_us u16].
constexpr uint8_t  ain_config_reply_version    = 1;
constexpr uint8_t  ain_config_reply_byte_count = 21;
constexpr uint8_t  ain_config_flag_sampling    = 0x01;  // the sampler is running
constexpr uint8_t  ain_config_flag_recording   = 0x02;  // log samples are going into the telemetry ring
// Log samples written to the telemetry ring per main-loop pass, at most.
constexpr uint8_t  ain_log_drain_budget        = 16;
constexpr uint8_t  ai_cal_source_none   = 0;            // defaults (nothing stored / stale scale)
constexpr uint8_t  ai_cal_source_eeprom = 1;
constexpr uint8_t  ai_cal_flag_one_eeprom_copy = 0x20;  // one of the two EEPROM copies is not good
constexpr uint8_t  ai_cal_flag_sd_mirror_ok = 0x01;     // the last EEPROM save also reached the SD
constexpr uint8_t  ai_cal_flag_ch2_repeat   = 0x40;     // Analog In 2 points from the other converter: repeat its calibration
static_assert((ai_cal_flag_ch2_repeat & (ai_cal_flag_one_eeprom_copy | ai_cal_flag_sd_mirror_ok | 0x1E)) == 0,
              "0xA7 flags: bits 1 to 4 are the held points");

// -----------------------------------------------------------------------------
// Qwiic / STEMMA QT jack (J2 on arena_12-18 v1.0 and on arena_10-14, both
// net-traced from teensy.kicad_sch; 10-14 at hardware commit 1e6c2ab): pin 1 GND, pin 2 +3.3V, pin 3 SDA -> Teensy D17 (SDA1),
// pin 4 SCL -> Teensy D16 (SCL1) — i.e. Wire1, a separate bus from the MCP4725
// DAC on Wire (D18/D19). Neither board has pull-ups on this bus; the Teensy's
// 22k pad pull-ups keep it idle-high when nothing is plugged in, and the
// Adafruit breakouts carry 10k each. 100 kHz for bring-up: tolerant of long
// (200 mm) cables and a PCA9548 mux in the chain.
// -----------------------------------------------------------------------------

constexpr uint8_t  qwiic_sda_pin              = 17;
constexpr uint8_t  qwiic_scl_pin              = 16;
// Build-time override for bench work on the bus speed, e.g.
//   PLATFORMIO_BUILD_FLAGS=-DQWIIC_I2C_CLOCK_HZ=400000 pixi run deploy-10-10-v2
// Every LAB-211/214 part supports 400 kHz; the default stays 100 kHz until the
// long-cable / many-device case is measured (docs/development/qwiic-bench-*.md).
#ifndef QWIIC_I2C_CLOCK_HZ
#define QWIIC_I2C_CLOCK_HZ 100000
#endif
constexpr uint32_t qwiic_i2c_clock_hz         = QWIIC_I2C_CLOCK_HZ;
constexpr uint8_t  qwiic_i2c_addr_min         = 0x08;   // 0x00-0x07 reserved
constexpr uint8_t  qwiic_i2c_addr_max         = 0x77;   // 0x78-0x7F reserved
constexpr uint8_t  qwiic_i2c_read_byte_count_max = 64;  // < Wire BUFFER_LENGTH (136) and response max
// Wire's own timeouts cost up to ~66 ms per address on a stuck bus (16 ms
// idle wait + 50 ms transfer), so a 112-address scan could outlast the 2 s
// watchdog. The scan stops at the first bus error or after this budget.
constexpr uint32_t qwiic_i2c_scan_budget_ms   = 500;

// -----------------------------------------------------------------------------
// Controller error display (g6_03 § 6) — "CE / NN" glyph held >= this long.
// -----------------------------------------------------------------------------

constexpr uint32_t error_display_hold_ms = 750;  // spec floor is 500 ms
// Brightness range of the controller's error glyph (the panels' own glyphs
// use 1). Open point of 2026-12-21, kept in this one place. In the 2P imaging
// mode no glyph is shown at all: the arena goes dark on an error.
constexpr uint8_t  error_glyph_range = 1;
// Range of ALL_ON (0xFF) until a host names one ([02 FF range]): range 2, a
// quarter of full (each range step halves the light). Range 0 (full) is for
// a host that asks for it.
constexpr uint8_t  all_on_range_default = 2;

enum ControllerError : uint8_t {
  CE_NONE            = 0,
  CE_UNKNOWN_CMD     = 1,   // unrecognized opcode
  CE_BAD_PAYLOAD_LEN = 2,   // 0x89: wrong offset, the payload names the expected one (u32)
  CE_BAD_PARAM       = 3,   // out-of-range pattern / frame index
  CE_SD_NOT_PRESENT  = 4,   // no SD card mounted
  CE_SD_FILE_ERROR   = 5,   // pattern file missing / unreadable
  CE_HEADER_CRC      = 6,   // pattern header CRC-8 mismatch / bad magic
  CE_FRAME_CRC       = 7,   // per-frame CRC-16 mismatch / bad FR magic; 0x8B: size or CRC-32 of the upload does not match
  CE_ARENA_MISMATCH       = 8,   // the pattern does not fit this controller: other columns, fewer rows than it drives, or a bad panel mask (PatternFit.h)
  CE_MANIFEST_WRITE_ERROR = 9,   // MANIFEST.bin or MANIFEST.txt write failed
  CE_DISPLAY_ACTIVE       = 10,  // command refused: display is running; stop first
  CE_SD_FORMAT_ERROR      = 11,  // SD.format() failed (purge-memory, 0x8F)
  CE_OLD_PATTERN          = 12,  // a frame holds a range byte above G6::range_max: a pattern file written
                                 // for the retired duty byte (rewrite it, or start the trial with a range)
  CE_NO_UPLOAD            = 13,  // 0x89 / 0x8B: no upload is open (begin again)
                                 // 14 is not used (a state of the link of 2026-12-31 had it)
  CE_UPLOAD_OPEN          = 15,  // refused, nothing changed: while an upload is open only Stop, 0x87-0x8D and reads run
};

// -----------------------------------------------------------------------------
// Misc timing.
// -----------------------------------------------------------------------------

constexpr uint32_t microseconds_per_second = 1'000'000;
// Open-loop pattern playback (metronome builds): how long before a frame
// boundary the playback clock steps to the frame that is due at it. In that
// time the main loop copies the frame it read ahead, patches it, writes the
// frame-number output and hands the frame to the send: about 0.2 ms, half of
// it the write of the Analog Out converter. The rest is for whatever the main
// loop is busy with when the step is due (a host command, the power-input
// poll: up to 0.14 ms seen on the bench, 2026-12-30; with a lead of 0.2 ms
// frames were late, 0.3 ms held without the converter write). The
// frame-number output on Analog Out leads the frame's first panel pair by
// this time less about 0.05 ms (not measured at the output). A step that is
// handed over after its boundary goes out one refresh period late.
// Never more than half a refresh period (CommandProcessor::playbackLeadUs).
constexpr uint32_t playback_lead_us = 500;
constexpr uint32_t milliseconds_per_second = 1'000;
constexpr uint32_t duration_tick_ms = 10;  // trial_params (0x08) Duration field unit

} // namespace constants
} // namespace AC
