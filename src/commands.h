#pragma once
#include <stdint.h>

namespace AC {

// G4-compatible host command opcodes. Not every opcode is supported by this
// G6 build — see CommandProcessor for the dispatcher. G6-dropped commands
// (DISPLAY_RESET, SWITCH_GRAYSCALE) are kept here so the wire protocol can
// still recognize and explicitly reject them.
enum ArenaCommands : uint8_t {
  ALL_OFF_CMD                 = 0x00,  // the display goes dark; outputs are left as they are (0x30 is Stop)
  SYSTEM_RESET_CMD            = 0x01,  // software system reset (SCB_AIRCR SYSRESETREQ)
  SET_PATTERN_ID_CMD          = 0x03,  // [03 03 id_lo id_hi] load 1-based pattern into Mode 3 at frame 0
  SWITCH_GRAYSCALE_CMD        = 0x06,  // dropped for G6
  TRIAL_PARAMS_CMD            = 0x08,  // "combined command": selects mode + pattern (Modes 2/3/4); param[11] = per-trial range, 0 = the byte stored in the pattern, 1..7 = range 0..6 (G6PanelProtocol.h); param[12] = Mode 4 loop input, 0 = Analog In 1, 1 = Analog In 1 - Analog In 2
  SET_REFRESH_RATE_CMD        = 0x16,
  GET_REFRESH_RATE_CMD        = 0x17,  // returns current refresh rate as uint16 LE Hz
  SET_PANEL_DISPLAY_MODE_CMD  = 0x1B,  // [02 1B mode] 0=oneshot 1=persist 2=triggered 3=gated; sticky. After boot: persist (blocking builds), the boot operating mode's one-shot (metronome builds)
  GET_PANEL_DISPLAY_MODE_CMD  = 0x1C,  // [01 1C] returns current panel display mode as single byte
  // Operating mode (src/OperatingMode.h, feature bit 15, metronome builds): one command sets the panel display mode and the refresh rate together.
  SET_OPERATING_MODE_CMD      = 0x1D,  // [02 1D mode] 0 Standard, 1 2P imaging; only while the display is stopped; reply as 0x1E
  GET_OPERATING_MODE_CMD      = 0x1E,  // [01 1E] → [ver=2, mode now (0xFF = custom), mode selected, panel display mode, refresh u16, tick source, flags (bit0 display running, bit1 dark on error), metronome Hz u16, ticks per frame u16, pairs per frame, all-on range, largest range, board id (constants.h board_id_*)] (16 B)
  STOP_DISPLAY_CMD            = 0x30,  // Stop: the display goes dark AND every output goes off (Analog Out 0 V, Digital IO 1-4 low, PWM off)
  STREAM_FRAME_CMD            = 0x32,
  GET_FRAMES_SENT_CMD         = 0x33,  // returns uint32 LE frames pushed to panels since boot/reset
  RESET_FRAMES_SENT_CMD       = 0x34,  // zeroes the frames-sent counter
  // PSRAM display (LAB-41/42): drive panels to render their locally-stored
  // PSRAM frame(s) via the V2 panel-protocol command (header 0x02). Grouped
  // here with the other display run-control / streaming commands. A test
  // command: flat frame index, no pattern concept; the host steps frames. The
  // range byte is required (issue #40); the controller sends panel opcodes
  // 0x60-0x63 only; hosts gate on 0xC2 feature bit 14 (bit 5 alone: the
  // last byte is still a duty, firmware before the range byte). 0x3B (PSRAM_PLAY,
  // controller-side auto-advance) was removed with that change and is
  // RETIRED: do not reuse the value, old hosts may still send it.
  DISPLAY_PSRAM_INDEX_CMD     = 0x3A,  // payload: uint16 LE index, uint8 range (0..6) — show one PSRAM frame
  GET_FILE_COUNT_CMD          = 0x80,  // returns pattern file count on SD as uint16 LE
  GET_PATTERN_FILENAME_CMD    = 0x82,  // [03 82 idx_lo idx_hi] 1-based; returns 1-byte-len + filename
  GET_PATTERN_INFO_CMD        = 0x88,  // [03 88 idx_lo idx_hi] 1-based; framed reply (13 B): header metadata, the range byte stored in frame 0, flags (bit0 = that byte is above the largest range: an old file that stores a duty) (cheap preview, no bulk download)
  GET_PATTERN_BLOCK_CMD       = 0x8C,  // [8C index u16, offset u32, length u16] block read, index 1-based; reply: file size u32, offset u32 (echo), pattern-list generation u16, index u16 (echo), then up to length (max 4096) bytes from offset. Index 0xFF00 = /MANIFEST.bin and 0xFF01 = /MANIFEST.txt (status 5 when the file is not on the card), so a host can build a ZIP of the card from blocks. The length was one byte (max 184) before the framed link (feature bits 13 and 20)
  // File upload (feature bit 20). The bytes go to a temporary file and the target changes only at the commit, so a broken upload leaves the card as it was. While it is open only Stop, these commands and reads (GET_...) run; the others get status 15. 30 s without a chunk end an upload.
  UPLOAD_BEGIN_CMD            = 0x87,  // [87 target u16, size u32, CRC-32 u32] target 0 = the staging file (0x83 then names it), 1..n = replace that pattern, 0xFF02 = panel firmware image; ends an upload that was left open; reply: largest chunk u16
  UPLOAD_CHUNK_CMD            = 0x89,  // [89 offset u32, 1..4096 bytes] in order; the last chunk again is accepted, not compared and not written again; reply: next offset u32. Status 2: wrong offset, the payload is the expected one; 13: no upload is open
  UPLOAD_COMMIT_CMD           = 0x8B,  // [8B] check size and CRC-32, then put the file in its place; reply: CRC-32 u32. Status 7: they do not match. Sent again after it was done: status 0 and the same CRC-32, until the next begin or cancel
  UPLOAD_CANCEL_CMD           = 0x8D,  // [8D] drop the open upload; status 0 also when there is none
  // RETIRED with the framed link: 0x84 (raw download), 0x85 (raw pattern upload), 0x8A (raw ZIP of the card), 0xE0 (raw firmware upload). Do not reuse the values: old hosts may still send them.
  SET_PATTERN_FILENAME_CMD    = 0x83,  // [83 index u16, name length u8, chars] rename (index 0 = the staging file); returns the new index u16
  DELETE_PATTERN_FILE_CMD     = 0x86,  // [03 86 idx_lo idx_hi] delete pattern file; idx=0 deletes pattern.temp
  PURGE_MEMORY_CMD            = 0x8F,  // [01 8F] format the SD card (wipes everything: patterns, firmware image, manifests); 8F, C8, C9 and D0 turn every output off first, as Stop does
  SET_AO_VOLTAGE_CMD          = 0xA0,  // [03 A0 mv_lo mv_hi] set the "Analog Out" BNC (MCP4725 DAC) 0-5000 mV
  GET_AO_VOLTAGE_CMD          = 0xA1,  // [01 A1] returns [mv u16 LE (DAC register), boot status, EEPROM default mv u16 LE, power-down bits]
  SET_AO_LUT_CMD              = 0xA2,  // [len A2 mode step_hz_lo step_hz_hi count_lo count_hi mv...] upload+start AO LUT
  SET_AO_MODE_CMD             = 0xA3,  // [02 A3 mode] 0=programmable (0xA0/0xA2) | 1=frame_number (DAC tracks frame index, 0-5V normalized)
  GET_ANALOG_IN_CMD           = 0xA4,  // [01 A4] returns Analog In 1 + 2 as two int16 LE mV (calibrated when a per-board record exists) + flags byte (bit0/1 ch cal applied, bit2 12-bit, bit3/4 ch at an end of the ADC range)
  // 0xA_ block layout (g6_03 § G4 opcode compatibility): 0xA0-0xA3 analog OUT,
  // 0xA4-0xA7 analog IN, 0xA8/0xA9 telemetry ring, 0xAA-0xAF digital I/O.
  // Background analog-in sampling (feature bit 2) is configured with 0x90/0x91.
  // Set/get pairs sit on adjacent even/odd opcodes (A0/A1, A6/A7, A8/A9,
  // AA/AB, AC/AD). G4 never used 0xA0-0xAF.
  GET_ANALOG_IN_RAW_CMD       = 0xA5,  // [01 A5] → raw ADC counts of Analog In 1 + 2 as two uint16 LE (one averaged read each)
  SET_ANALOG_CAL_CMD          = 0xA6,  // [len A6 ch action args] ch 1|2; action 0/1 = sample point A/B with the applied voltage [mv i16 LE] (held in RAM, replies with sample statistics), 3 = commit the pair ([unix time u32]), 4 = discard, 2 = set deadband [mv u16], 0xFF = clear; other accepted actions reply with the record (as 0xA7). docs/analog-calibration.md
  GET_ANALOG_CAL_CMD          = 0xA7,  // [01 A7] → [version adc_bits source flags] + 2×[valid raw_a(x16 u16) mv_a(i16) raw_b(x16 u16) mv_b(i16) deadband_mv(u16) unix_time(u32)] (34 B)
  SET_TELEMETRY_CMD           = 0xA8,  // [04 A8 flags rate_lo rate_hi] (or [02 A8 flags]) telemetry ring: flags bit0 = record events (default ON at boot), bit7 = synthetic producer (cmd 0xFE records at `rate`/s, T1 bench); bit4 = watchdog bits present, then bit6 = watchdog OFF, bit5 = starve (bench test, Health.h); bits 1-3 reserved
  GET_TELEMETRY_BLOCK_CMD     = 0xA9,  // [08 A9 ack_seq(u32) max_bytes(u16) flags] free records with seq <= ack_seq, then reply 18-byte header + whole records from the read cursor (not freed until acked); layout in src/Telemetry.h + README § Telemetry ring
  SET_DIGITAL_OUT_CMD         = 0xAA,  // [03 AA channel state] drive "Digital IO 1/2 (5V)" BNC HIGH/LOW (requires role out_programmable; off auto-promotes); channel 3|4 = "Digital IO 3/4 (5V)", only in SET_DIO34 mode 1 (no auto-promote)
  GET_DIGITAL_OUT_CMD         = 0xAB,  // [01 AB] returns current state of Digital IO 1 and 2 data pins as two bytes
  SET_DIO_ROLE_CMD            = 0xAC,  // [03 AC port role] port 1|2; role 0=off 1=in_trigger 2=out_programmable 3=out_debug_framescan
  GET_DIO_ROLE_CMD            = 0xAD,  // [01 AD] returns [role1, level1, role2, level2] (level = live pin read, BNC level in input roles)
  SET_DIO34_CMD               = 0xAE,  // [03 AE mode edges] "Digital IO 3/4 (5V)" pair (shared direction line): mode 0 = both inputs, 1 = both programmable outputs (drive with 0xAA channel 3|4); edges = input edge logging, bits 1:0 port 3, bits 3:2 port 4 (0 off, 1 rising, 2 falling, 3 both), bits 7:4 reserved 0; edges go to the telemetry ring as STATE kind 15 (src/DioPair.h); gate on 0xCB flags bit 7
  GET_DIO34_PWM_CMD           = 0x93,  // [01 93] PWM on "Digital IO 3/4 (5V)": [ver 1, flags (bit0 present, bit1 pair is in output mode, bit2 timer running, bit3 dropped by the host timeout), duty3 u16, duty4 u16 (thousandths), period_us u32, periods u32, timeout_s u8, timeouts u8]; feature bit 9 (src/DioPair.h "PWM")
  SET_DIO34_PWM_CMD           = 0x92,  // [04 92 channel duty u16] duty of port 3|4 in thousandths, 0..1000; [05 92 period_us u32] period of both ports, 100..1000000 us (boot default 1000); [08 92 channel duty u16 period_us u32] both; only in SET_DIO34 mode 1; [02 92 timeout_s] host timeout (boot default 10 s, 0 = off): a duty set here drops to 0 when no host command arrived for that long; reply as 0x93
  GET_DIO34_CMD               = 0xAF,  // [01 AF] returns [flags (bit0 present, bit1 edges being recorded), mode, edges, level3, level4, overflow_episodes u16 LE]; flags = 0 on a board without the ports
  // 0xB0-0xBF: external sensors on the Qwiic/STEMMA QT jack (J2 on arena_12-18 and arena_10-14 = Wire1).
  // Generic I2C bridge first; sensor-level commands (e.g. a calibrated light
  // read once LAB-211 picks a part) belong in this block too.
  GET_I2C_SCAN_CMD            = 0xB0,  // [01 B0] Qwiic bus scan; returns [count, addr...] 7-bit addresses that ACKed (0x08-0x77)
  I2C_TRANSFER_CMD            = 0xB1,  // [len B1 addr wlen w... rlen] write-then-read (repeated start); returns the rlen bytes read
  // 0x90-0x9F: sampled inputs and timed outputs (PWM on Digital IO 3/4, 0x92/0x93). In this block SET is even and GET is odd. Background analog-in sampling (src/AinSampler.h, feature bit 2); 0xB2-0xBF stay
  // reserved for Qwiic sensor commands (g6_03). Opcodes decided 2026-12-13; g6_03 still has to list them.
  SET_ANALOG_IN_CONFIG_CMD    = 0x90,  // [04 90 active_mask log_hz_lo log_hz_hi] active_mask bit0 Analog In 1, bit1 Analog In 2 (0 = sampling off; metronome builds sample always and the mask selects the logged channels); log rate 0 (off), 10, 50, 100, 250 or 500 Hz; reply as 0x91
  GET_ANALOG_IN_CONFIG_CMD    = 0x91,  // [01 91] → [ver=1, active_mask, sample_hz u16, log_hz u16, flags (bit0 sampling, bit1 log samples are being recorded), samples u32, missed u32, log_lost u32, isr_max_us u16] (21 B)
  // The metronome (src/Metronome.h, feature bit 15): counters of the spread send and of the conversions between sends; the 1 ms samples it stores. 0x96 is left unused.
  SET_METRONOME_CMD           = 0x94,  // [02 94 flags] bit0 = clear the counters; reply as 0x95
  GET_METRONOME_CMD           = 0x95,  // [01 95] → 52-byte record: ver, flags, rate, ticks per frame, pairs, lost ticks (u8, saturating), ticks, frames, late slots, skipped slots, skipped frames, conversions taken / skipped / missed, samples, samples held, longest tick interrupt, last frame duration (CommandProcessor::metronomeReply)
  GET_ANALOG_SAMPLES_CMD      = 0x97,  // [06 97 first u32 max u8] → [ver=1, flags, next u32, first u32, count, count x (ai1_mv i16, ai2_mv i16, supply_ma u16, flags)]: the stored 1 ms samples from number `first` (0xFFFFFFFF = the latest), at most 26
  // Power input of the arena_10-10 v2 (src/PowerInput.h, LAB-365). Set even / get odd, as the rest of the 0x90 block; 0x98 / 0x99 are left unused (the bench builds before 2026-12-19 had get 0x98 / set 0x99). Not in g6_03 yet.
  SET_POWER_INPUT_CMD         = 0x9A,  // [02 9A 00] PD off ([03 9A 00 A5] forces it in a PD session) | [02 9A 01] or [04 9A 01 ma u16] PD on, ask for up to ma | [05 9A 02 pos ma u16] request one object | [03 9A 03 A5] hard reset (restarts the arena on USB-C power); reply: the status record of [01 9B], echoed as 0x9A
  GET_POWER_INPUT_CMD         = 0x9B,  // [01 9B] status record (PG, IMON, USB-C PD state, source objects); [02 9B 01] raw FUSB302 registers (bench); [02 9B 02] IMON window average since the last such query; [02 9B 03] trace since the last PD start (entries: src/PowerInput.cpp)
  GET_LINK_COUNTERS_CMD       = 0x9C,  // [9C] host link since the start: ver u8 = 2, then u32: commands run, bad frames, frames cut short by the next one, commands refused before they ran, bytes dropped (in no good frame), replies sent, replies dropped (29 B); feature bit 20
  SET_ETHERNET_IP_ADDRESS_CMD = 0xC0,  // reserved — not yet implemented
  GET_ETHERNET_IP_ADDRESS_CMD = 0xC1,
  GET_CONTROLLER_INFO_CMD     = 0xC2,  // returns {version, capability_bitmap, mac[6]}
  SET_DIAG_OUTPUT_CMD         = 0xC3,  // [len=2,0xC3,on] mute/unmute DEBUG_SERIAL diagnostics
  GET_DIAG_OUTPUT_CMD         = 0xC4,  // returns current g_dbg_on state (0/1)
  SET_SPI_CLOCK_CMD           = 0xC5,  // [len=3,0xC5,lo,hi] uint16 LE MHz; echoes applied MHz
  GET_SPI_CLOCK_CMD           = 0xC6,  // returns current SPI clock as uint16 LE MHz
  G6_PANEL_STORAGE_MODE_CMD   = 0xC7,  // reserved — not yet implemented; [02 C7 mode] 0=SD 1=local storage
  G6_PROGRAM_PANEL_CMD        = 0xC8,  // [02 C8 panel_number] reflash one panel from /firmware/panel.bin via SPI ISP (panel_number 1-based, matches panel-map)
  G6_VERIFY_PANEL_CMD         = 0xC9,  // [02 C9 panel_number] CRC the panel's RUNNING app flash vs /firmware/panel.bin footer (panel_number 1-based)
  GET_HEALTH_CMD              = 0xCA,  // [01 CA] read-only controller health: loop/SD/SPI/USB counters + reset-surviving breadcrumb (issue #50; layout in README § Health)
  GET_CRASHREPORT_CMD         = 0xCC,  // [01 CC] raw 128 B of OCRAM 0x2027FF80..0x20280000: PJRC arm_fault_info_struct (44 B) + PJRC breadcrumbs; never cleared by this read (gate on 0xCB flags bit 3 = crash report, NOT the telemetry bit)
  GET_FIRMWARE_VERSION_CMD    = 0xCB,  // [01 CB] build identity: {ver, rows, cols, flags, sha[8], date[10], branch[24]} = 46 bytes, compiled in from git (src/Version.h; gated by capability bit 7 like 0xCA)
  GET_SD_INFO_CMD             = 0xCD,  // [01 CD] SD card identity + volume geometry: {ver, flags, card_type, fat_type, sectors u32, bytes_per_cluster u32, cid[16], sd_status_maint, sd_diag} = 30 bytes; O(1) (SdFat caches CID/CSD at mount); gate on 0xCB flags bit 5
  // 0xD0/0xD1 are taken by the panel inventory (PANEL_INVENTORY_SCAN / GET_PANEL_INVENTORY, PR 59).
  GET_ACTIVE_ROWS_CMD         = 0xD2,  // [01 D2] returns [active rows, rows of this build, cols, source (0 = default: all rows, 1 = stored in EEPROM, 2 = damaged record: all rows)] (src/ArenaRows.h); gate on 0xCB ver >= 2
  SET_ACTIVE_ROWS_CMD         = 0xD3,  // [02 D3 rows] store how many panel rows this controller drives (1..rows of this build) in EEPROM and apply it, 0 = erase the setting; only with the display stopped; reply as 0xD2. Frames, SD patterns and 0xCB rows follow it; rows above it are never addressed
  GET_PANEL_REPLY_STATS_CMD   = 0xD4,  // [01 D4] panel reply check summary (totals, bit-shift histogram, last bad reply, bad count per panel); [02 D4 panel] one panel's counters (panel 1-based). src/PanelReply.h (feature bit 3)
  SET_PANEL_REPLY_CHECK_CMD   = 0xD5,  // [02 D5 flags] bit0 = check panel replies (default on at boot), bit1 = clear the counters; [03 D5 flags period] also sets the panel temperature log period in 100 ms units (boot default 10 = 1 Hz, 0 = on change; feature bit 8); reply as [01 D4]
  GET_PANEL_TAIL_CMD          = 0xD8,  // [01 D8] latest reply-tail values of every panel (temperature, status flags, age), [02 D8 panel] one panel's full record with counts (panel 1-based); no panel traffic, allowed while the display runs (feature bit 8)
  GET_PANEL_BANK_WINDOWS_CMD  = 0xDC,  // [02 DC panel] ONE panel's bank-window tables (1-based): [panel status, format, flags, active mode, 4 x u16 active ns, stored mode, 4 x u16 stored ns] = 21 bytes; [03 DC panel page] page 1 = Triggered table (format 2), 2 = chip id, label, configuration checksum (format 3), feature bit 11; display stopped; only for panel firmware with the command (feature bit 10)
  SET_PANEL_BANK_WINDOWS_CMD  = 0xDD,  // [0D DD first last action mode 4 x u16 LE ns] set the bank-window table of panels first..last (1-based): action 0 = RAM only, 1 = apply and store, 2 = erase the stored record; the controller adds the check byte, waits out the panel's flash write and reads every panel back; reply [first, last, ok count, one result byte per panel]; display stopped
  SET_PANEL_INFO_CMD          = 0xD9,  // [0C D9 first last action type u16 serial u32 date u16] panel label (panel command 0x08): action 1 = store on ONE panel (first == last), 2 = erase on first..last; date = days since 2000-01-01; reply as 0xDD; display stopped (feature bit 11)
  GET_PANEL_IDENTITY_CMD      = 0xDE,  // [01 DE] identity sweep summary; [02 DE panel] one panel's record: [state, sweep id, page 0, page 1, page 2 (20 B each)] = scan mode + standard table, Triggered table, chip id + label + configuration checksum, as read by the last sweep (0xD0 action 2); no panel traffic (src/PanelIdentity.h, feature bit 11)
  SET_PANEL_TRIG_WINDOWS_CMD  = 0xDF,  // [0C DF first last action 4 x u16 LE ns] or [0D DF ... flags] Triggered (2P line sync) table of panels first..last (panel command 0x07): action 0 = this session, 1 = apply and store, 2 = erase; flags bit0 = the trigger fires on the rising edge (absent or 0 = falling), other bits 0 (feature bit 14); reply as 0xDD; the HOST checks the sum against the rig's line period; display stopped (feature bit 11)
  GET_PANEL_DIAG_CMD          = 0xD6,  // [02 D6 panel] ask ONE panel (1-based) for its diagnostics record (temperature, counters); display must be stopped; reply [panel status, 20 payload bytes]. Only for panels whose firmware has the query: older panel firmware shows PE04 (feature bit 6)
  PANEL_RAW_CMD               = 0xD7,  // feature bit 19 (builds with -DBENCH_PANEL_RAW): [n D7 panel read_len msg...] send ONE panel (1-based) the 1..32 message bytes as given (the host sets the header parity), then if read_len > 0 (<= 32) wait 2 ms and clock read_len bytes; reply = those bytes as read. Display must be stopped
  GET_LED_SCAN_CMD            = 0xDA,  // feature bit 18 (boards with the supply current monitor: arena_10-10 v2; src/LedScan.h): [01 DA] status record; [03 DA panel row] one pixel row of results, 20 x int16 in 0.01 mA per LED, panel 1..40
  LED_SCAN_CMD                = 0xDB,  // feature bit 18: [02 DB 00] stop | [04..08 DB mode first last [hold_10ms lit_ms dark_ms settle_ms]] start, every LED of panels first..last, one at a time; mode 1 = panel by panel, 2 = position by position (one LED position on each panel in turn); 0 or absent = default times. Display must be stopped (CE_DISPLAY_ACTIVE, status 10, otherwise); refused with status 1 and a text while the start-up panel scan is due or a fingerprint or identity sweep runs; any command but a status read stops the scan. Reply as [01 DA]
  SET_SD_DIAG_CMD             = 0xCE,  // [02 CE flags] bench A/B switches for the SD fast path: bit0 legacy seek (skip contiguousRange at the NEXT pattern open → FAT-chain walk), bit1 no same-index skip (every 0x70 reads); reply echoes the flags; readback = GET_SD_INFO byte 29 (bit2 = applied); gate on 0xCB flags bit 6
  // 0xD0-0xDF: panel fleet (commands addressing the installed panels as a fleet).
  PANEL_INVENTORY_SCAN_CMD    = 0xD0,  // [02 D0 action] re-probe the fleet: 2 = presence, then read every panel's identity and tables for 0xDE (feature bit 11); 0 presence (keeps fingerprints of panels still present), 1 presence + fresh fingerprint sweep; replies with page 0 of 0xD1 (feature bit 0)
  GET_PANEL_INVENTORY_CMD     = 0xD1,  // [01 D1] | [02 D1 first] per-panel presence + firmware fingerprint, 32-panel pages (PanelInventory.h); no panel traffic (feature bit 0)
  // Panel firmware image transfer to the controller SD (g6_03 § Panel firmware update).
  GET_FIRMWARE_INFO_CMD       = 0xE3,  // [01 E3] reply: 32-byte footer {magic[8], version[16], crc32 LE, size LE}
  // Frame-position block (G4-compatible X axis at 0x70; Y axis reserved for a
  // future G6 version, mirroring G4 setPositionX/setPositionY at 0x70/0x71).
  SET_FRAME_POSITION_CMD      = 0x70,  // Mode 3: host-commanded frame index (set-position-x; G4 setPositionX)
  SET_POSITION_Y_CMD          = 0x71,  // reserved — not yet implemented (future set-position-y; G4 setPositionY)
  GET_FRAME_POSITION_CMD      = 0x72,  // [01 72] returns cur_frame_index + frame_count (get-position-x), both uint16 LE
  GET_POSITION_Y_CMD          = 0x73,  // reserved — not yet implemented (future get-position-y)
  ALL_ON_CMD                  = 0xFF,  // [01 FF] every pixel on at the all-on range; [02 FF range] sets that range (0..6) first (feature bit 14)
};

} // namespace AC
