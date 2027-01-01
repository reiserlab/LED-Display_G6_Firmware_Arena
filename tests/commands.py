# Opcode constants mirroring src/commands.h (AC::ArenaCommands enum).
# Keep in sync with the C source; this is the single Python source of truth.
# `pixi run check-commands` (scripts/check_commands.py, also in CI and in
# tests/test_command_table.py) compares every opcode and feature bit here with
# the firmware's by name and value, in both directions.

ALL_OFF_CMD                 = 0x00
SYSTEM_RESET_CMD            = 0x01   # software system reset (SCB_AIRCR SYSRESETREQ)
SET_PATTERN_ID_CMD          = 0x03   # [03 03 id_lo id_hi] load 1-based pattern into Mode 3 at frame 0
SWITCH_GRAYSCALE_CMD        = 0x06   # dropped for G6 — firmware returns status=1
TRIAL_PARAMS_CMD            = 0x08   # Modes 2/3/4; param[11] = per-trial range: 0 = the pattern's stored byte, 1-7 = range 0-6
SET_REFRESH_RATE_CMD        = 0x16
GET_REFRESH_RATE_CMD        = 0x17   # returns uint16 LE Hz
SET_PANEL_DISPLAY_MODE_CMD  = 0x1B   # [02 1B mode] 0=oneshot 1=persist 2=triggered 3=gated; after boot: persist (blocking builds), one-shot (metronome builds)
GET_PANEL_DISPLAY_MODE_CMD  = 0x1C   # [01 1C] returns current panel display mode as single byte
SET_OPERATING_MODE_CMD      = 0x1D   # [02 1D mode] 0 Standard, 1 2P imaging; only while the display is stopped; reply as 0x1E
GET_OPERATING_MODE_CMD      = 0x1E   # [01 1E] → 16-byte mode record (tests/metronome_codec.py)
STOP_DISPLAY_CMD            = 0x30
STREAM_FRAME_CMD            = 0x32
DISPLAY_PSRAM_INDEX_CMD     = 0x3A   # payload: uint16 LE index, uint8 range 0-6 (required): show one PSRAM frame (test command)
PSRAM_PLAY_REMOVED_CMD      = 0x3B   # removed (was controller-side auto-advance); answers as an unknown command; the value is retired
GET_FRAMES_SENT_CMD         = 0x33   # returns uint32 LE
RESET_FRAMES_SENT_CMD       = 0x34
SET_FRAME_POSITION_CMD      = 0x70
SET_POSITION_Y_CMD          = 0x71   # reserved, not implemented: answers as an unknown command
GET_FRAME_POSITION_CMD      = 0x72   # [01 72] returns cur_frame_index + frame_count, both uint16 LE
GET_POSITION_Y_CMD          = 0x73   # reserved, not implemented: answers as an unknown command
GET_FILE_COUNT_CMD          = 0x80   # returns uint16 LE
GET_PATTERN_FILENAME_CMD    = 0x82
GET_PATTERN_INFO_CMD        = 0x88   # [03 88 idx_lo idx_hi] 1-based; framed reply (13 B): header metadata + frame-0 range byte + flags (bit 0 = old file)
SET_PATTERN_FILENAME_CMD    = 0x83
GET_PATTERN_FILE_CMD        = 0x84   # removed: a pattern file is read in blocks (0x8C); the value is retired
SET_PATTERN_FILE_CMD        = 0x85   # removed: a file is written with 0x87, 0x89, 0x8B; the value is retired
DELETE_PATTERN_FILE_CMD     = 0x86
GET_SD_ARCHIVE_CMD          = 0x8A   # removed: the host builds an archive from block reads; the value is retired
UPLOAD_BEGIN_CMD            = 0x87   # args: target u16 (0 staging, 1..n replace, 0xFF02 panel firmware), size u32, CRC-32 u32; reply: largest chunk u16
UPLOAD_CHUNK_CMD            = 0x89   # args: offset u32, 1 to 4096 bytes; reply: next offset u32
UPLOAD_COMMIT_CMD           = 0x8B   # checks size and CRC-32, then the file is in place; reply: CRC-32 u32
UPLOAD_CANCEL_CMD           = 0x8D   # drops an open upload
GET_PATTERN_BLOCK_CMD       = 0x8C   # args: index u16 (1-based, or 0xFF00 / 0xFF01), offset u32, length u16; reply: file size u32, offset u32, pattern-list generation u16, index u16, then up to 4096 bytes
PURGE_MEMORY_CMD            = 0x8F   # formats the SD card (wipes everything, not just /patterns)
SET_FIRMWARE_FILE_CMD       = 0xE0   # removed: 0x87 with target 0xFF02; the value is retired
SET_AO_VOLTAGE_CMD          = 0xA0   # [03 A0 mv_lo mv_hi] set the "Analog Out" BNC (MCP4725) 0-5000 mV
GET_AO_VOLTAGE_CMD          = 0xA1   # [01 A1] returns [mv u16 LE (DAC register), boot status, EEPROM default mv u16 LE, power-down bits]
SET_AO_LUT_CMD              = 0xA2   # [len A2 mode step_hz_lo step_hz_hi count_lo count_hi mv...] upload+start AO LUT
SET_AO_MODE_CMD             = 0xA3   # [02 A3 mode] 0=programmable | 1=frame_number (DAC tracks frame index, 0-5V)
GET_ANALOG_IN_CMD           = 0xA4   # [01 A4] returns Analog In 1+2 as two int16 LE mV + flags byte
GET_ANALOG_IN_RAW_CMD       = 0xA5   # [01 A5] → raw ADC counts, two uint16 LE
SET_ANALOG_CAL_CMD          = 0xA6   # [len A6 ch action args] sample point A/B, commit, discard, deadband, clear
GET_ANALOG_CAL_CMD          = 0xA7   # [01 A7] → 34-byte calibration record; flags (byte 3) bit 6 = Analog In 2 points from the other converter, repeat its calibration
SET_TELEMETRY_CMD           = 0xA8   # [04 A8 flags rate_lo rate_hi] or [02 A8 flags]; bit0 = record events (default ON), bit7 = synthetic producer at rate/s; bit4 = watchdog bits present (bit6 off, bit5 starve)
GET_TELEMETRY_BLOCK_CMD     = 0xA9   # [08 A9 ack_seq(u32) max_bytes(u16) flags] ack cursor + framed chunk of ring records; see telemetry_codec.py
SET_DIGITAL_OUT_CMD         = 0xAA   # [03 AA ch state] drive "Digital IO 1/2 (5V)" BNC (role-gated, #135)
GET_DIGITAL_OUT_CMD         = 0xAB   # [01 AB] returns Digital IO 1 and 2 data-pin state as two bytes
SET_DIO34_CMD               = 0xAE   # [03 AE mode edges] Digital IO 3/4 pair: mode 0 inputs / 1 outputs; edges bits 1:0 port 3, 3:2 port 4 (0 off, 1 rising, 2 falling, 3 both)
GET_DIO34_PWM_CMD           = 0x93   # [01 93] returns [ver, flags (bit0 present, bit1 output mode, bit2 timer running, bit3 dropped by host timeout), duty3 u16, duty4 u16, period_us u32, periods u32, timeout_s u8, timeouts u8] (feature bit 9)
SET_DIO34_PWM_CMD           = 0x92   # [04 92 ch duty16] / [05 92 period_us32] / [08 92 ch duty16 period_us32] / [02 92 timeout_s] (host timeout, default 10 s, 0 = off); duty in thousandths, period 100..1000000 us; SET_DIO34 mode 1 only; reply as 0x93
GET_DIO34_CMD               = 0xAF   # [01 AF] returns [flags (bit0 present, bit1 edges being recorded), mode, edges, level3, level4, overflow_episodes u16 LE]
SET_POWER_INPUT_CMD         = 0x9A   # PROVISIONAL: [02 9A 00] PD off | [02 9A 01] / [04 9A 01 ma] PD on | [05 9A 02 pos ma] request | [03 9A 03 A5] hard reset
GET_POWER_INPUT_CMD         = 0x9B   # PROVISIONAL (LAB-365, src/PowerInput.h): [01 9B] power-input status record; [02 9B 01] raw FUSB302 registers; [02 9B 02] supply current window; [02 9B 03] trace since the last PD start
GET_LINK_COUNTERS_CMD       = 0x9C   # reply: version 2 and seven u32 counters of the host link (tests/test_host_link.py)
SET_DIO_ROLE_CMD            = 0xAC   # [03 AC port role] 0=off 1=in_trigger 2=out_programmable 3=out_debug_framescan
GET_DIO_ROLE_CMD            = 0xAD   # [01 AD] returns [role1, level1, role2, level2]
GET_I2C_SCAN_CMD            = 0xB0   # [01 B0] Qwiic (Wire1) bus scan; returns [count, addr...] 7-bit addresses that ACKed
I2C_TRANSFER_CMD            = 0xB1   # [len B1 addr wlen w... rlen] Qwiic write-then-read (repeated start); returns rlen bytes
SET_ANALOG_IN_CONFIG_CMD    = 0x90   # [04 90 active_mask log_hz_lo log_hz_hi] background analog-in sampling; reply as 0x91
GET_ANALOG_IN_CONFIG_CMD    = 0x91   # [01 91] → 21-byte sampler record (src/AinSampler.h)
SET_METRONOME_CMD           = 0x94   # [02 94 flags] bit0 = clear the counters; reply as 0x95
GET_METRONOME_CMD           = 0x95   # [01 95] → 52-byte counters record (tests/metronome_codec.py)
GET_ANALOG_SAMPLES_CMD      = 0x97   # [06 97 first u32 max u8] → stored 1 ms samples (tests/metronome_codec.py)
SET_ETHERNET_IP_ADDRESS_CMD = 0xC0   # reserved, not yet implemented
GET_ETHERNET_IP_ADDRESS_CMD = 0xC1
GET_CONTROLLER_INFO_CMD     = 0xC2   # returns {version, capability_bitmap, mac[6], N, features[N]} (bit5 = io_ext, bit6 = ai_cal, bit7 = health)
SET_DIAG_OUTPUT_CMD         = 0xC3
GET_DIAG_OUTPUT_CMD         = 0xC4   # returns 0 or 1
SET_SPI_CLOCK_CMD           = 0xC5   # [len=3,0xC5,lo,hi] uint16 LE MHz; echoes applied MHz
GET_SPI_CLOCK_CMD           = 0xC6   # returns uint16 LE MHz
GET_HEALTH_CMD              = 0xCA   # [01 CA] read-only health telemetry + reset-surviving breadcrumb (issue #50); 66-byte LE payload, see test_health.py
GET_CRASHREPORT_CMD         = 0xCC   # [01 CC] raw 128 B PJRC CrashReport region (0x2027FF80..); gate on 0xCB flags bit 3 (crash report)
GET_FIRMWARE_VERSION_CMD    = 0xCB   # [01 CB] build identity {ver, rows, cols, flags, sha[8], date[10], branch[24]} = 46 bytes; see test_firmware_version.py
GET_SD_INFO_CMD             = 0xCD   # [01 CD] SD card identity + geometry {ver, flags, card_type, fat_type, sectors u32, bytes_per_cluster u32, cid[16], maint, sd_diag} = 30 bytes; gate on 0xCB flags bit 5
GET_ACTIVE_ROWS_CMD         = 0xD2   # [01 D2] returns [active rows, rows of this build, cols, source (0 default, 1 stored, 2 damaged record)]; gate on 0xCB ver >= 2
SET_ACTIVE_ROWS_CMD         = 0xD3   # [02 D3 rows] store + apply the active panel rows (EEPROM), 0 = erase the setting; display must be stopped; reply as 0xD2
GET_PANEL_TAIL_CMD          = 0xD8   # [01 D8] latest reply-tail values of every panel; [02 D8 panel] one panel's record (panel 1-based) (feature bit 8)
GET_PANEL_REPLY_STATS_CMD   = 0xD4   # [01 D4] panel reply check summary; [02 D4 panel] one panel's counters (panel 1-based) (feature bit 3)
SET_PANEL_REPLY_CHECK_CMD   = 0xD5   # [02 D5 flags] bit0 = check panel replies (default on), bit1 = clear the counters; reply as [01 D4]
GET_PANEL_BANK_WINDOWS_CMD  = 0xDC   # [02 DC panel] ONE panel's bank-window tables (1-based): 21 bytes, tests/panel_bank_codec.py; display stopped (feature bit 10)
SET_PANEL_INFO_CMD          = 0xD9   # [0C D9 first last action type u16 serial u32 date u16] panel label; store on one panel, erase on a range; reply as 0xDD
GET_PANEL_IDENTITY_CMD      = 0xDE   # [01 DE] sweep summary; [02 DE panel] [state, sweep id, 3 x 20-byte pages] (src/PanelIdentity.h)
SET_PANEL_TRIG_WINDOWS_CMD  = 0xDF   # [0C DF first last action 4 x u16 ns] Triggered table of panels first..last; reply as 0xDD
SET_PANEL_BANK_WINDOWS_CMD  = 0xDD   # [0D DD first last action mode 4 x u16 ns] set the table of panels first..last; reply [first, last, ok count, result per panel]; display stopped
GET_PANEL_DIAG_CMD          = 0xD6   # [02 D6 panel] diagnostics record of ONE panel (1-based): [panel status, 20 payload bytes]; display stopped; only for panel firmware with the query (feature bit 6)
PANEL_RAW_CMD               = 0xD7   # [n D7 panel read_len msg...] one raw message to ONE panel (1-based), then read_len bytes read back; display stopped (feature bit 19)
GET_LED_SCAN_CMD            = 0xDA   # [01 DA] LED scan status record (36 B); [03 DA panel row] one pixel row, 20 x int16 in 0.01 mA (feature bit 18)
LED_SCAN_CMD                = 0xDB   # [02 DB 00] stop | [04..08 DB mode first last [hold_10ms lit_ms dark_ms settle_ms]] start; a running scan ends at any command that is not one of the status reads the dispatcher lets through (src/CommandProcessor.cpp, "A running LED scan owns the panels"; 0xC2 is not one of them) (feature bit 18)
SET_SD_DIAG_CMD             = 0xCE   # [02 CE flags] bench A/B: bit0 legacy seek (next open), bit1 no same-index skip; echoes flags; readback 0xCD byte 29
G6_PANEL_STORAGE_MODE_CMD   = 0xC7   # reserved, not implemented: answers as an unknown command
G6_PROGRAM_PANEL_CMD        = 0xC8   # [02 C8 panel_number] REFLASHES one panel from /firmware/panel.bin (1-based); never send it in a test without being asked
G6_VERIFY_PANEL_CMD         = 0xC9   # [02 C9 panel_number] CRC running app vs /firmware/panel.bin
PANEL_INVENTORY_SCAN_CMD    = 0xD0   # [02 D0 action] 0 presence (keeps fingerprints), 1 presence + fresh fingerprints, 2 presence + identity sweep (feature bit 11); replies with page 0 (src/PanelInventory.h)
GET_PANEL_INVENTORY_CMD     = 0xD1   # [01 D1] | [02 D1 first] presence + fingerprint pages (src/PanelInventory.h)
GET_FIRMWARE_INFO_CMD       = 0xE3   # 32-byte panel.bin footer {magic[8], version[16], crc32, size}
ALL_ON_CMD                  = 0xFF


# 0xC2 feature bitmap (after the MAC): bit k = feature k.
FEATURE_PANEL_INVENTORY = 0
FEATURE_QWIIC_I2C       = 1
FEATURE_AI_SAMPLER      = 2   # 0x90/0x91 background analog-in sampling + logging
FEATURE_PANEL_REPLY_CHECK = 3
FEATURE_MODE4_INPUT     = 4   # trial-params param[12]: Mode 4 loop input
FEATURE_PANEL_DIAG      = 6   # 0xD6 panel diagnostics query
FEATURE_AI_CAL_SHORT_SPAN = 7   # 0xA6 commit takes a method byte (Analog Out loopback, short span)
FEATURE_DIO34_PWM       = 9   # 0x92/0x93 PWM on Digital IO 3/4
FEATURE_PANEL_IDENTITY = 11       # 0xDE, 0xD0 action 2, 0xDC pages, 0xDF, 0xD9
FEATURE_PANEL_BANK_WINDOWS = 10   # 0xDC/0xDD read and set the panels' bank-window table
FEATURE_PANEL_TAIL      = 8   # panel reply tail: 0xD8 latest values, telemetry kinds 20-22, 0xD5 takes an optional period byte
FEATURE_PATTERN_BLOCK_READ = 13  # 0x8C: read a pattern file in blocks
FEATURE_BOOT_SCAN_FLAG  = 12  # 0xD0/0xD1 flags bit 0x20: the boot panel scan (or its retry) is still due
FEATURE_PSRAM_RANGE     = 5   # 0x3A takes [index u16, last byte u8] (a duty before bit 14, a range 0-6 with it)
FEATURE_RANGE_BYTE      = 14  # the last byte of every display block is a brightness range 0-6; 0x88 is 13 B; Stop turns all outputs off; 0xDF takes a trigger edge

FEATURE_MODES_METRONOME = 15  # 0x1D/0x1E operating modes, 0x94/0x95 metronome counters, 0x97 1 ms samples (non-blocking builds)
FEATURE_POWER_INPUT     = 16  # this build has 0x9A/0x9B (arena_10-10 v2)
FEATURE_LED_SCAN        = 18  # 0xDA/0xDB LED scan: supply current of every LED, one at a time (arena_10-10 v2 build)
FEATURE_PANEL_RAW       = 19  # 0xD7: one raw message to one panel
FEATURE_FRAMED_LINK     = 20  # the framed host link: every command and reply in a checked frame, file uploads in chunks, 0x9C
FEATURE_LARGER_PATTERN  = 17  # an SD pattern with the build's columns and more rows than the active rows is played (rows 1..active sent)

RANGE_MAX = 6                      # largest brightness range; G6::range_max in src/G6PanelProtocol.h
PATTERN_INFO_FLAG_OLD_FILE = 0x01  # 0x88 byte [12] bit 0: the stored byte is above RANGE_MAX


def controller_features(payload) -> int:
    """Feature bitmap from a 0xC2 payload as an int; 0 when absent or truncated."""
    payload = bytes(payload)
    if len(payload) < 9:
        return 0
    n = payload[8]
    if len(payload) < 9 + n:
        return 0
    return int.from_bytes(payload[9:9 + n], "little")
