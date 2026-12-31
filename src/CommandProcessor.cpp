#include "CommandProcessor.h"
#include "AinSampler.h"
#include "ArenaRows.h"
#include "Crc.h"
#include "ErrorGlyph.h"
#include "Health.h"
#include "QwiicBus.h"
#include "PowerInput.h"
#include "LedScan.h"
#include "LedScanGate.h"
#include "Metronome.h"
#include "Version.h"
#include "Telemetry.h"
#include <EEPROM.h>
#include "PanelReply.h"
#include "BootDiag.h"
#include "DioPair.h"
#include <Wire.h>

// The files in the card's root that a host can read besides the patterns, in the
// order the 0x8A archive stores them. GET_PATTERN_BLOCK serves entry i as index
// kBlockRootFileBase + i. Paths start with '/'; the archive name is the rest.
// Reply text of every command that refuses a range byte above the largest range.
static const char kRangeRefusedText[] = "range must be 0 to 6 (0 = full, each step half): not sent";
static_assert(G6::range_max == 6, "kRangeRefusedText names the largest range");

static const char *const kSdRootFiles[] = {
  AC::constants::manifest_bin_path,
  AC::constants::manifest_txt_path,
};

using namespace AC;
using namespace AC::constants;

// Late boot step: once panel_late_boot_blank_ms after reset, and only while the
// display is idle, blank again (reaches panels that dropped the setup() blanks
// during a PE window), then run the boot presence scan + fingerprint sweep. A
// display the host started before then cancels the step: the host owns the
// inventory from here (0xD0 when idle), because a deferred scan would land in
// the display's first inter-trial ALL_OFF and delay the next trial. An SD
// transfer in flight only postpones it. If panels are still absent, blank and
// rescan once more, panel_boot_inventory_retry_ms later (same cancel rule). A
// host 0xD0 in the meantime replaces the boot scan.
void CommandProcessor::serviceLateBootBlank() {
  if (!late_boot_blank_pending_) return;
  // The cancel is latched: a display the host starts at ANY time before the step (or its
  // retry) cancels it, also one that has ended again by the time the step is due. With
  // the check only at the due time, a short trial inside the wait left the scan armed
  // and it then ran in the gap before the next trial. The error glyph is not a host
  // display: it cancels only when it is showing at the due time (as before).
  const bool due = (int32_t)(millis() - late_boot_due_ms_) >= 0;
  const bool host_display = state_ != ArenaState::ALL_OFF && state_ != ArenaState::ERROR_DISPLAY;
  if (host_display || (due && state_ != ArenaState::ALL_OFF)) {
    late_boot_blank_pending_ = false;
    DBG_PRINTF("[boot] panel scan skipped: display started before it (rescan with 0xD0)\n");
    return;
  }
  if (!due) return;
  if (dl_active_ || ul_active_ || ar_active_) return;
  ++late_boot_tries_;
  enterAllOff();
  if (late_boot_tries_ == 1 && inventory_.presenceValid()) {
    late_boot_blank_pending_ = false;
    return;
  }
  // Presence scan: ~2.4 s with 48 panels absent, past the 2 s watchdog.
  if (!Health::watchdogSuspend()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, PANEL_INVENTORY_SCAN_CMD);
  beginPanelInventory();
  if (!Health::watchdogResume()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, PANEL_INVENTORY_SCAN_CMD);
  if (inventory_.anyAbsent() && late_boot_tries_ < 2) {
    late_boot_due_ms_ = millis() + panel_boot_inventory_retry_ms;
  } else {
    late_boot_blank_pending_ = false;
  }
}

FLASHMEM void CommandProcessor::beginPanelInventory() {
  inventory_.scanPresence();
  inventory_.startFingerprints(/*log_when_done=*/true);
#ifdef DEBUG_SERIAL
  SentinelPrint diag;
  inventory_.printPresence(diag);
#endif
}

// A bulk or stream command takes the panels (or blocks for seconds): end a
// running LED scan first. Plain binary commands are handled in handleBinaryCommand.
void CommandProcessor::stopLedScanFor(const ParsedCommand &cmd) {
#ifdef LED_SCAN_ENABLED
  if ((cmd.is_bulk || cmd.is_stream) && LedScan::running()) LedScan::stop(isp_);
#else
  (void)cmd;
#endif
}

#ifndef LED_SCAN_ENABLED
static_assert(!led_scan_present, "feature bit 18 is set in a build without the LED scan");
#endif

void CommandProcessor::serviceLedScan() {
#ifdef LED_SCAN_ENABLED
  if (!LedScan::running()) return;
  // The sweep check is a second guard: a scan cannot start while the start-up scan is due
  // (LedScanGate.h), and a rescan command (0xD0) ends the scan before it starts a sweep.
  if (state_ != ArenaState::ALL_OFF || inventory_.fingerprintActive()) { LedScan::stop(isp_); return; }
  LedScan::service(isp_);
#endif
}

void CommandProcessor::serviceInventory() {
  if (!inventory_.fingerprintActive()) return;
  // Same gate as 0xC8/0xC9: ISP traffic only while the display is stopped and
  // no SD transfer is in flight. A running display pauses the sweep.
  if (state_ != ArenaState::ALL_OFF || dl_active_ || ul_active_ || ar_active_) return;
  // One step on an unresponsive panel can take ~3.4 s (400 ms ENTER retry +
  // 3 s VERIFY_CRC poll), past the 2 s watchdog: run it in the long-op window.
  if (!Health::watchdogSuspend()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, PANEL_INVENTORY_SCAN_CMD);
  const bool done = inventory_.fingerprintStep();
  if (!Health::watchdogResume()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, PANEL_INVENTORY_SCAN_CMD);
  if (done && inventory_.logWhenDone()) {
#ifdef DEBUG_SERIAL
    SentinelPrint diag;
    inventory_.printFingerprints(diag);
#endif
#ifdef PANEL_IDENTITY_AT_BOOT
    startIdentitySweep();   // bench builds: every panel's identity and tables, after the boot fingerprints
#endif
  }
}

FLASHMEM void CommandProcessor::startIdentitySweep() {
  identity_.start(ArenaRows::panels(), [this](uint8_t i) { return inventory_.responding(i); });
}

// One page of one panel per pass (about 5 ms). Same gate as the fingerprint
// sweep, and after it: both address the panels.
void CommandProcessor::serviceIdentity() {
  if (!identity_.active()) return;
  if (state_ != ArenaState::ALL_OFF || dl_active_ || ul_active_ || ar_active_) return;
  if (inventory_.fingerprintActive()) return;
#ifdef LED_SCAN_ENABLED
  if (LedScan::running()) return;
#endif
  if (identity_.step(isp_)) {
#ifdef DEBUG_SERIAL
    SentinelPrint diag;
    identity_.print(diag);
#endif
  }
}

// One conversion of analog input `input` (0, 1) when no sampler runs. Metronome
// builds: on the converter the metronome samples that input with (Analog In 2:
// ADC2), so that a calibration point taken here fits the samples. False when
// that converter gave no reading: there is no second try on the other
// converter, whose counts differ. (Points in force may still be older ones of
// the other converter: constants.h, ai_cal_flag_ch2_repeat.)
static bool ainReadDirect(uint8_t input, int &raw) {
#ifdef PERF_ASYNC_FRAME
  uint16_t r = 0;
  if (!Metronome::readInputDirect(input, r)) return false;
  raw = (int)r;
#else
  raw = analogRead(input ? ain2_pin : mode4_ain_pin);
#endif
  return true;
}

// Bipolar BNC volts from an ADC reading: the OPA2277 front-end maps ±10 V at
// the BNC to 0..3.3 V at the ADC with midscale = 0 V (nominal; per-board
// calibration is F2). Shared by GET_ANALOG_IN and the Mode 4 loop so both
// report the same volts for the same counts.
static inline float ainVoltsFromRaw(float raw) {
  float frac = raw / (float)adc_full_scale_counts;  // 0..1
  return (frac - 0.5f) * 2.0f * mode4_ain_input_range_volts;
}

void CommandProcessor::begin() {
  Wire.begin();   // also done by initAnalogOut(), which main.cpp calls earlier
  Wire.setClock(400000);

  // Analog inputs (F1, analog-input-plan § 3): 12-bit conversions with 16x
  // hardware averaging on both ADCs. Must precede any analogRead().
  analogReadResolution(adc_resolution_bits);
  analogReadAveraging(adc_averaging);
  // Per-board calibration record (F2) from EEPROM; defaults when absent/stale.
  ainCalLoad();

  if (qwiic_present) QwiicBus::begin(qwiic_i2c_clock_hz);

  // Digital IO boot roles (#135). Port 1 ("Digital IO 1 (5V)", J3): a driven-
  // LOW programmable output, as this firmware has always booted. Port 2
  // ("Digital IO 2 (5V)", J4): in_trigger — U3 in B→A so the BNC feeds the
  // panels' EINT net through the J30 shunt (external trigger for the
  // triggered/gated panel display modes). This REPLACES the old pair of
  // main.cpp setupExternalTriggerInput() + unconditional output init here,
  // which together left D35 driving the EINT net against U3 (boot contention)
  // — applyDioRole tri-states the data pin before flipping direction.
  // Teensy pin 33 (R25→EINT) stays at its power-on INPUT default so nothing
  // else drives the EINT net.
  applyDioRole(1, DioRole::kOutProgrammable);
  applyDioRole(2, DioRole::kInTrigger);
  // Digital IO 3/4 (boards that have them): both inputs, no edge logging.
  DioPair::begin();
}

// Apply a DIO role with contention-safe pin-transition ordering. The
// SN74LVC1T45 translator drives its A side (our data pin's net) whenever
// DIR=LOW, so: to an output role, flip DIR HIGH FIRST (translator releases the
// A net; the BNC floats for ~µs) and only then drive the data pin; to an
// input/off role, tri-state the data pin FIRST and only then flip DIR LOW.
// Note for rigs with the J30 shunt installed: port 2's A net feeds the panels'
// EINT fanout through R216 regardless of role — an out_programmable port 2
// pulses the panel trigger net whenever it toggles (hardware property, not
// firmware-preventable).
//
// The frame-scan gate is written from interrupts (metronome builds: raised by
// the tick interrupt, lowered by the DMA-complete interrupt). The gate's pin
// list and the pin itself therefore change in one masked step, list first: an
// interrupt in between would otherwise raise a pin that has just left the
// frame-scan role, and nothing would lower it again (a programmable output
// stuck high, and on port 2 with J30 the panel trigger net with it).
void CommandProcessor::applyDioRole(uint8_t port, DioRole role) {
  const uint8_t data = (port == 1) ? do1_data_pin : do2_data_pin;
  const uint8_t dir  = (port == 1) ? do1_dir_pin  : do2_dir_pin;
  uint32_t primask;
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  __disable_irq();
  dio_role_[port - 1] = role;
  // Keep the SpiManager frame-scan gate in sync (one slot per port).
  spi_.setFramescanGatePins(
      dio_role_[0] == DioRole::kOutFramescan ? (int16_t)do1_data_pin : (int16_t)-1,
      dio_role_[1] == DioRole::kOutFramescan ? (int16_t)do2_data_pin : (int16_t)-1);
  pinMode(dir, OUTPUT);
  if (role == DioRole::kOutProgrammable || role == DioRole::kOutFramescan) {
    digitalWrite(dir, HIGH);   // translator A side becomes an input (stops driving)
    pinMode(data, OUTPUT);
    digitalWrite(data, LOW);   // defined level before anything observes the BNC
  } else {
    pinMode(data, INPUT);      // we stop driving FIRST
    digitalWrite(dir, LOW);    // then the translator turns around (BNC → A net)
  }
  if (!primask) __enable_irq();
  DBG_PRINTF("[cmd] dio role port=%u -> %s\n", (unsigned)port, dioRoleName(role));
}

const char *CommandProcessor::dioRoleName(DioRole role) const {
  switch (role) {
    case DioRole::kOff:             return "off";
    case DioRole::kInTrigger:       return "in_trigger";
    case DioRole::kOutProgrammable: return "out_programmable";
    case DioRole::kOutFramescan:    return "out_debug_framescan";
  }
  return "?";
}

// ---------------------------------------------------------------------------
// Command dispatch
// ---------------------------------------------------------------------------

void CommandProcessor::processCommand() {
  // Drain one command from each source per loop iteration. Net first
  // (lower-latency TCP path), then serial. Each source uses its own
  // response buffer; current_source_ tells the handlers which one to
  // send the reply back through.
  //
  // A source with an active 0x84 download (dl_active_, issue #16 fix 2),
  // 0x85 upload (ul_active_), or 0x8A archive (ar_active_, PR #27 review
  // point 2) is skipped here even if it has a newly-parsed command waiting.
  //
  // Downloads and archives: sendRaw() flushes any queued response frame
  // before writing raw bytes, so handling a new command on that same source
  // would splice a framed response into the middle of the in-flight raw
  // byte stream, corrupting it from the client's point of view.
  //
  // Uploads: a command that hands off to serviceUpload() is deliberately
  // left un-consumed (hasCommand() stays true) so parseIncoming() doesn't
  // mistake its still-arriving raw file bytes for a new framed command.
  // handleBulkWriteCommand()'s return value says whether THIS call handed
  // off (true) or was fully, synchronously handled already (false). See
  // the ul_* fields' comment in CommandProcessor.h (PR #27 review point 1)
  // for why consuming based on the stale global ul_active_ flag instead let
  // a REJECTED command get redispatched, and re-rejected, on every loop()
  // iteration for as long as an UNRELATED transfer on the other source ran.
  //
  // Either way, the command stays queued until the transfer finishes. The
  // OTHER source is unaffected — that's the concurrency fix 2 is for.
  if (net_.hasCommand() && !(dl_active_ && dl_source_ == &net_)
                        && !(ul_active_ && ul_source_ == &net_)
                        && !(ar_active_ && ar_source_ == &net_)
      && !(i2c_pending_ && i2c_source_ == &net_)) {
    current_source_ = &net_;
    DioPair::hostActivity();   // PWM host timeout (DioPair.h): a command arrived. NOT renewed when it ends.
    const ParsedCommand &cmd = net_.command();
    stopLedScanFor(cmd);
    if (cmd.is_bulk) {
      const bool fw_upload = (cmd.cmd == SET_FIRMWARE_FILE_CMD);  // synchronous image upload: 30 s watchdog window
      if (fw_upload && !Health::watchdogSuspend()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, cmd.cmd);
      bool async_handoff = handleBulkWriteCommand(cmd);
      if (fw_upload && !Health::watchdogResume()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, cmd.cmd);
      if (!async_handoff) net_.commandConsumed();
    } else if (cmd.is_stream) {
      handleStreamCommand(cmd);
      net_.commandConsumed();
    } else {
      handleBinaryCommand(cmd);
      net_.commandConsumed();
    }
  }
  if (serial_.hasCommand() && !(dl_active_ && dl_source_ == &serial_)
                           && !(ul_active_ && ul_source_ == &serial_)
                           && !(ar_active_ && ar_source_ == &serial_)
      && !(i2c_pending_ && i2c_source_ == &serial_)) {
    current_source_ = &serial_;
    DioPair::hostActivity();
    const ParsedCommand &cmd = serial_.command();
    stopLedScanFor(cmd);
    if (cmd.is_bulk) {
      const bool fw_upload = (cmd.cmd == SET_FIRMWARE_FILE_CMD);  // synchronous image upload: 30 s watchdog window
      if (fw_upload && !Health::watchdogSuspend()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, cmd.cmd);
      bool async_handoff = handleBulkWriteCommand(cmd);
      if (fw_upload && !Health::watchdogResume()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, cmd.cmd);
      if (!async_handoff) serial_.commandConsumed();
    } else if (cmd.is_stream) {
      handleStreamCommand(cmd);
      serial_.commandConsumed();
    } else {
      handleBinaryCommand(cmd);
      serial_.commandConsumed();
    }
  }
  current_source_ = nullptr;
}

void CommandProcessor::handleBinaryCommand(const ParsedCommand &cmd) {
  const uint32_t t_rx_us = micros();  // telemetry CMD.t_us: receipt time, before dispatch
  const uint8_t *buf = cmd.data;
  uint8_t claimed_len = buf[0];
  if (cmd.data_len - 1 != claimed_len) {
    // Malformed framing — drop silently to keep the wire quiet.
    return;
  }

  uint8_t pos = 1;
  uint8_t command_byte = buf[pos++];
  DBG_PRINTF("[cmd] handleBinary cmd=0x%02X len=%u\n",
             command_byte, (unsigned)cmd.data_len);

  // Health breadcrumb (issue #50): "dispatching opcode X". Handlers that hit
  // SD/SPI re-mark with their own op (innermost wins); cleared after the switch.
  Health::mark(Health::OP_CMD, command_byte);
  last_cmd_rx_us_ = t_rx_us;  // FRAME.req_age_us origin for SET_FRAME_POSITION

  // Synchronous handlers that legitimately run longer than the 2 s watchdog
  // (SD format, panel ISP program/verify, ZIP entry collection over 258 files)
  // pause it for the dispatch; everything else must finish in well under 2 s.
  const bool long_op = command_byte == PURGE_MEMORY_CMD || command_byte == G6_PROGRAM_PANEL_CMD
                    || command_byte == G6_VERIFY_PANEL_CMD || command_byte == GET_SD_ARCHIVE_CMD
                    || command_byte == PANEL_INVENTORY_SCAN_CMD;  // presence rescan: ~2.4 s with 48 panels absent
  if (long_op && !Health::watchdogSuspend()) {
    // The RTWDOG refused the 30 s window (unlock/RCS timeout; state unknown).
    // Proceed anyway, but leave a trace: STATE(telemetry, code 0xEE, arg opcode).
    Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, command_byte);
  }

#ifdef LED_SCAN_ENABLED
  // A running LED scan owns the panels: only plain status reads leave it running.
  if (LedScan::running() && command_byte != GET_LED_SCAN_CMD && command_byte != LED_SCAN_CMD
      && command_byte != GET_POWER_INPUT_CMD && command_byte != GET_ANALOG_IN_CONFIG_CMD
      && command_byte != GET_ANALOG_IN_CMD && command_byte != GET_ANALOG_IN_RAW_CMD
      && command_byte != GET_HEALTH_CMD
      && command_byte != GET_FIRMWARE_VERSION_CMD && command_byte != GET_PANEL_IDENTITY_CMD
      && command_byte != GET_OPERATING_MODE_CMD && command_byte != GET_METRONOME_CMD
      && command_byte != GET_ANALOG_SAMPLES_CMD) {
    LedScan::stop(isp_);
  }
#endif

  // The file a 0x8C block read left open belongs to that read only: any other
  // command (it may rename, delete or rewrite files, or start a display) closes it.
  // Bulk writes and streamed frames do not come through here and close it themselves.
  if (command_byte != GET_PATTERN_BLOCK_CMD) endBlockRead();

  // Set by a handler that sends its reply later (0xB0/0xB1 → serviceI2c()),
  // which then also writes the telemetry CMD record.
  bool cmd_deferred = false;
  // Set by 0x8C for a good block from the file an earlier block left open: a file
  // is hundreds of these, and one CMD record each would overrun the telemetry ring.
  bool cmd_unrecorded = false;

  switch (command_byte) {
    case ALL_OFF_CMD:
      enterAllOff();
      current_source_->sendResponse(command_byte, 0, "All-Off Received");
      break;

    case ALL_ON_CMD:
      // PR #27 review point 8: a state transition mid-transfer doesn't
      // disrupt the transfer itself (serviceDownload()/serviceUpload()/
      // serviceArchive() don't read state_ at all) or corrupt anything (SD
      // is SDIO, not shared with the panel SPI path, and loop() is
      // single-threaded so accesses are naturally serialized), but it's
      // still confusing at the bench to have the arena visibly change while
      // an SD transfer nobody can see is still in flight, so refuse it.
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      // [01 FF] all-on at the all-on range; [02 FF range] sets that range
      // first. A value above the largest range is refused: nothing is sent
      // and the display stays as it is.
      if (claimed_len != 1 && claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [01 FF] or [02 FF range]");
        break;
      }
      if (claimed_len == 2) {
        if (!G6::range_valid(buf[pos])) {
          current_source_->sendResponse(command_byte, 1, kRangeRefusedText);
          break;
        }
        all_on_range_ = buf[pos];
      }
      if (!enterAllOn()) {
        // The display did not start (dark, ALL_OFF): not acknowledged.
        current_source_->sendResponse(command_byte, 1, "refresh timer unavailable");
        break;
      }
      current_source_->sendResponse(command_byte, 0, "All-On Received");
      break;

    case STOP_DISPLAY_CMD:
      // Stop: the display goes dark and every output goes off. ALL_OFF (0x00)
      // and the end of a timed trial blank the display only.
      // First no further frame starts (the sender runs in an interrupt and
      // would start frames during the Analog Out write below). Then the
      // outputs: they do not wait for the dark frames, which use the panel
      // bus. Then the display goes dark.
      {
#ifdef PERF_ASYNC_FRAME
        spi_.disarmRefreshTimer();
#endif
        const bool outputs_ok = outputsOff();
        enterAllOff();
        if (!outputs_ok) {
          current_source_->sendResponse(command_byte, 1, "Display stopped; Analog Out did not answer (I2C)");
          break;
        }
      }
      current_source_->sendResponse(command_byte, 0, "Display has been stopped");
      break;

    case SET_REFRESH_RATE_CMD: {
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 16 hz_lo hz_hi]");
        break;
      }
      uint16_t rate;
      memcpy(&rate, buf + pos, sizeof(rate));
#ifdef PERF_ASYNC_FRAME
      // 0 is not a rate: refused, not acknowledged without a change (the
      // blocking builds keep their old answer until they are removed).
      if (rate == 0) {
        current_source_->sendResponse(command_byte, 1, "refresh rate must be 1 or more");
        break;
      }
#endif
      if (rate > 0) {
#ifdef PERF_ASYNC_FRAME
        // A frame period is a whole number of metronome ticks, at least one
        // per panel pair (SpreadSchedule.h). Refused here, before anything
        // changes, so a wrong rate cannot stop a running display.
        if (!Spread::rate_valid(metronome_hz, rate, SpiManager::pairsFor(ArenaRows::panels()))) {
          current_source_->sendResponse(command_byte, 1,
              "refresh rate must divide the metronome rate and leave one tick per panel pair");
          break;
        }
#endif
        refresh_rate_hz_ = rate;
        refresh_rate_explicit_ = true;
        if (state_ != ArenaState::ALL_OFF &&
            !spi_.armRefreshTimer(refresh_rate_hz_)) {  // running timer: LDVAL update only
          current_source_->sendResponse(command_byte, 1, "refresh timer unavailable");
          break;
        }
      }
      current_source_->sendResponse(command_byte, 0, "");
      break;
    }

    case GET_REFRESH_RATE_CMD: {
      uint16_t hz = (uint16_t)refresh_rate_hz_;
      uint8_t payload[2] = { (uint8_t)(hz), (uint8_t)(hz >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case SET_PANEL_DISPLAY_MODE_CMD: {
      // [02, 1B, mode]  mode uint8: 0=oneshot 1=persist 2=triggered 3=gated
      if (claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 1B mode]");
        break;
      }
      uint8_t mode = buf[pos];
      if (mode > 3) {
        current_source_->sendResponse(command_byte, 1,
                                      "mode must be 0-3 (oneshot/persist/triggered/gated)");
        break;
      }
      panel_disp_mode_ = mode;
      patchDispMode();  // apply immediately to the currently-buffered frame
      current_source_->sendResponse(command_byte, 0, &mode, 1);
      DBG_PRINTF("[cmd] set-panel-display-mode mode=%u\n", (unsigned)mode);
      break;
    }

    case GET_PANEL_DISPLAY_MODE_CMD:
      current_source_->sendResponse(command_byte, 0, &panel_disp_mode_, 1);
      break;

#ifdef PERF_ASYNC_FRAME
    case SET_OPERATING_MODE_CMD: {
      // [02 1D mode] — one row of OpMode::table: panel display mode, refresh
      // rate and tick source together. Only while the display is stopped, so
      // a run never changes its timing under the experiment.
      if (claimed_len != 2 || !OpMode::valid(buf[pos])) {
        current_source_->sendResponse(command_byte, 1,
            "Expected [02 1D mode], mode 0 Standard, 1 2P imaging");
        break;
      }
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, 1, "stop the display first");
        break;
      }
      const OpMode::Row &row = OpMode::table[buf[pos]];
      if (!Spread::rate_valid(metronome_hz, row.refresh_hz, SpiManager::pairsFor(ArenaRows::panels()))) {
        // Cannot happen with the table and the builds as they are (40 panels
        // at 8 kHz still leave one tick per pair); kept so a new row or rate
        // fails here and not as a display that never starts.
        current_source_->sendResponse(command_byte, 1, "this build's metronome cannot send that mode");
        break;
      }
      op_mode_ = buf[pos];
      panel_disp_mode_ = row.panel_disp_mode;
      refresh_rate_hz_ = row.refresh_hz;
      refresh_rate_explicit_ = false;
      operatingModeReply(command_byte);
      DBG_PRINTF("[cmd] set-operating-mode %u\n", (unsigned)op_mode_);
      break;
    }

    case GET_OPERATING_MODE_CMD:
      operatingModeReply(command_byte);
      break;

    case SET_METRONOME_CMD: {
      // [02 94 flags] bit0 = clear the counters.
      if (claimed_len != 2 || (buf[pos] & ~0x01) != 0) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 94 flags], flags bit0 = clear the counters");
        break;
      }
      if (buf[pos] & 0x01) {
        Metronome::clearCounters();
        spi_.clearSpreadCounters();
      }
      metronomeReply(command_byte);
      break;
    }

    case GET_METRONOME_CMD:
      metronomeReply(command_byte);
      break;

    case GET_ANALOG_SAMPLES_CMD:
      handleGetAnalogSamples(buf + pos, claimed_len);
      // A reader polls this 40 or more times a second: a successful read gets
      // no telemetry CMD record (as the telemetry drain itself).
      cmd_unrecorded = current_source_->lastResponseStatus() == 0;
      break;
#endif  // PERF_ASYNC_FRAME

    case GET_ETHERNET_IP_ADDRESS_CMD:
      current_source_->sendResponse(command_byte, 0, net_.ipAddress());
      break;

    case GET_CONTROLLER_INFO_CMD:
      handleGetControllerInfo();
      break;

    case GET_HEALTH_CMD:
      handleGetHealth();
      break;

    case GET_FIRMWARE_VERSION_CMD:
      handleGetFirmwareVersion();
      break;

    case GET_CRASHREPORT_CMD:
      handleGetCrashReport();
      break;

    case GET_SD_INFO_CMD:
      handleGetSdInfo();
      break;

    case SET_SD_DIAG_CMD:
      handleSetSdDiag(cmd);
      break;

    case SET_DIAG_OUTPUT_CMD:
      // [len=2, 0xC3, on]: mute (0) / unmute (non-zero) DEBUG_SERIAL
      // diagnostics on the shared USB-CDC pipe. Always accepted so the wire
      // protocol is uniform across builds; only has an effect when DEBUG_SERIAL
      // is compiled in. Missing arg defaults to on.
      g_dbg_on = (claimed_len >= 2) ? (buf[pos] != 0) : true;
      current_source_->sendResponse(command_byte, 0, g_dbg_on ? "diag on" : "diag off");
      break;

    case TRIAL_PARAMS_CMD:
      handleTrialParams(cmd);
      break;

    case SET_FRAME_POSITION_CMD:
      handleSetFramePosition(cmd);
      break;

    case GET_FRAME_POSITION_CMD: {
      // [01 72] → payload: cur_frame_index (uint16 LE), frame_count (uint16 LE).
      // Reflects the live index in any pattern mode (2/3/4) and 0/0 when no
      // pattern is open. Lets a host poll playback position and direction.
      uint16_t idx = cur_frame_index_;
      uint16_t n   = frame_count_;
      uint8_t payload[4] = {
          (uint8_t)(idx), (uint8_t)(idx >> 8),
          (uint8_t)(n),   (uint8_t)(n >> 8),
      };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case DISPLAY_PSRAM_INDEX_CMD:
      handleDisplayPsramIndex(cmd);
      break;


    case GET_FRAMES_SENT_CMD: {
      uint32_t n = spi_.framesSent();
      uint8_t payload[4] = {
          (uint8_t)(n),
          (uint8_t)(n >> 8),
          (uint8_t)(n >> 16),
          (uint8_t)(n >> 24),
      };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case RESET_FRAMES_SENT_CMD:
      spi_.resetFramesSent();
      current_source_->sendResponse(command_byte, 0, "");
      break;

    case GET_FILE_COUNT_CMD: {
      uint16_t n = sd_.patternCount();
      uint8_t payload[2] = { (uint8_t)(n), (uint8_t)(n >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case GET_PATTERN_FILENAME_CMD: {
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 82 idx_lo idx_hi]");
        break;
      }
      uint16_t idx;
      memcpy(&idx, buf + pos, sizeof(idx));
      const char *name = sd_.patternName(idx);
      if (!name) {
        current_source_->sendResponse(command_byte, 1, "Index out of range");
        break;
      }
      // Response: 1-byte length + filename chars (no null terminator).
      uint8_t len = (uint8_t)strlen(name);
      uint8_t payload[1 + AC::constants::pattern_name_byte_count];
      payload[0] = len;
      memcpy(payload + 1, name, len);
      current_source_->sendResponse(command_byte, 0, payload, 1 + len);
      break;
    }

    case GET_PATTERN_INFO_CMD: {
      // [03 88 idx_lo idx_hi] — cheap pattern metadata for preview (no bulk
      // download, no ALL_OFF). Framed reply: 13-byte little-endian payload
      //   frame_count u16 · gs u8 · rows u8 · cols u8 · arena u8 · observer u8
      //   · file_size u32 · range u8 (the byte stored in frame 0, panel 0)
      //   · flags u8: bit0 = that byte is above the largest range, so the file
      //     was written for the retired duty byte (an old file). Such a file
      //     plays only with a per-trial range (TRIAL_PARAMS param[11]).
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 88 idx_lo idx_hi]");
        break;
      }
      uint16_t idx;
      memcpy(&idx, buf + pos, sizeof(idx));
      SdManager::PatternMeta m;
      uint8_t err = sd_.readPatternInfo(idx, m);
      if (err != CE_NONE) {
        current_source_->sendResponse(command_byte, err, "pattern info read failed");
        break;
      }
      uint8_t payload[13];
      payload[0] = (uint8_t)(m.frame_count);
      payload[1] = (uint8_t)(m.frame_count >> 8);
      payload[2] = m.gs_val;
      payload[3] = m.rows;
      payload[4] = m.cols;
      payload[5] = m.arena_id;
      payload[6] = m.observer_id;
      memcpy(payload + 7, &m.file_size, sizeof(m.file_size));  // u32 LE
      payload[11] = m.range;
      payload[12] = G6::range_valid(m.range) ? 0 : pattern_info_flag_old_file;
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case SET_PATTERN_FILENAME_CMD: {
      // [len, 0x83, idx_lo, idx_hi, name_len, char0..charN]
      if (claimed_len < 4) {
        current_source_->sendResponse(command_byte, 1, "Too short");
        break;
      }
      uint16_t idx;
      memcpy(&idx, buf + pos, sizeof(idx));
      pos += 2;

      uint8_t name_len = buf[pos++];
      if (name_len == 0 || name_len >= AC::constants::pattern_name_byte_count ||
          claimed_len < (uint8_t)(4 + name_len)) {
        current_source_->sendResponse(command_byte, 1, "Bad name length");
        break;
      }
      if (idx > sd_.patternCount()) {
        current_source_->sendResponse(command_byte, 1, "Index out of range");
        break;
      }
      // PR #27 point 8 follow-up: a rename re-sorts the 1-based index space
      // (invalidating the dl_idx_/ul_idx_ latched by in-flight transfers) and
      // a promote (idx 0) moves pattern.temp — possibly the very file an
      // idx-0 upload has open. Renames are rare and transfers are short, so
      // refuse outright rather than tracking the shift.
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }

      char new_name[AC::constants::pattern_name_byte_count];
      memcpy(new_name, buf + pos, name_len);
      new_name[name_len] = '\0';

      // Recreate /patterns if a prior purge-memory (0x8F) wiped it; cheap
      // and idempotent when the directory already exists (mirrors
      // handleSetFirmwareFile / the 0x85 handler above).
      SD.mkdir(AC::constants::pattern_dir);

      uint16_t new_idx = 0;
      uint8_t  err     = sd_.renamePattern(idx, new_name, &new_idx);
      if (err != CE_NONE) {
        current_source_->sendResponse(command_byte, err, "Rename failed");
        break;
      }
      uint8_t payload[2] = { (uint8_t)new_idx, (uint8_t)(new_idx >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] set-pattern-filename idx=%u -> '%s' new_idx=%u\n",
                 (unsigned)idx, new_name, (unsigned)new_idx);
      break;
    }

    case GET_PATTERN_BLOCK_CMD: {
      // [08 8C idx_lo idx_hi off_b0..b3 len]  Framed reply, 12 B + data:
      //   file size u32 LE, the request's offset u32 LE, pattern-list generation
      //   u16 LE, the request's index u16 LE, then
      //   min(len, kBlockMaxBytes, size - offset) bytes from offset.
      // offset == size gives the header alone. The host reads a file as a series
      // of these, one request at a time, so no reply is larger than one frame: a
      // host serial layer with a small input queue (Chrome's on macOS holds about
      // 1 KB and drops what does not fit) cannot be overrun, which a 0x84 stream
      // does. The echoed index and offset let the host refuse a reply that belongs
      // to an earlier request. The generation (SdManager::generation()) changes
      // when a file is added, deleted, renamed or rewritten: a host that sees it
      // change between two blocks has parts of two different files and must start
      // over. It counts from 1 at every boot, so a host also drops a partly read
      // file when the connection is lost.
      // Indexes kBlockRootFileBase and up are not patterns but the two manifest
      // files in the card's root (+0 MANIFEST.bin, +1 MANIFEST.txt), read the
      // same way. With them a host can read everything the 0x8A archive holds
      // (both manifests, then every pattern) in framed blocks and build the same
      // ZIP itself. A manifest that is not on the card answers CE_SD_FILE_ERROR
      // ("File not found"), as 0x8A leaves such a file out; without a mounted
      // card the answer is CE_SD_NOT_PRESENT, so "no card" never reads as "no
      // manifest". Every rewrite of the manifests moves the generation
      // (SdManager::writeManifest).
      // Refused while a display runs and during any 0x84/0x85/0x8A transfer.
      // Every refusal closes the file an earlier block left open.
      if (state_ != ArenaState::ALL_OFF) {
        endBlockRead();
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE, "Stop display first");
        break;
      }
      if (dl_active_ || ul_active_ || ar_active_) {
        endBlockRead();
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      if (claimed_len != 8) {
        endBlockRead();
        current_source_->sendResponse(command_byte, 1, "Expected [08 8C idx_lo idx_hi off(4) len]");
        break;
      }
      uint16_t idx;
      uint32_t offset;
      memcpy(&idx, buf + pos, sizeof(idx));
      memcpy(&offset, buf + pos + 2, sizeof(offset));
      uint8_t want = buf[pos + 6];
      if (want > kBlockMaxBytes) want = kBlockMaxBytes;
      if (!sd_.available()) {
        endBlockRead();
        current_source_->sendResponse(command_byte, CE_SD_NOT_PRESENT, "SD card not present");
        break;
      }
      const bool root_file = idx >= kBlockRootFileBase;
      if (root_file ? (uint16_t)(idx - kBlockRootFileBase) >= kBlockRootFileCount
                    : (idx == 0 || idx > sd_.patternCount())) {
        endBlockRead();
        current_source_->sendResponse(command_byte, 1, "Index out of range");
        break;
      }
      const bool continuing = blk_open_ && blk_idx_ == idx;
      if (!continuing) {
        endBlockRead();
        char path[sizeof(AC::constants::pattern_dir) + AC::constants::pattern_name_byte_count + 1];
        static_assert(sizeof(path) >= sizeof(AC::constants::manifest_bin_path) &&
                      sizeof(path) >= sizeof(AC::constants::manifest_txt_path),
                      "the 0x8C path buffer must hold a manifest path");
        if (root_file) {
          snprintf(path, sizeof(path), "%s", kSdRootFiles[idx - kBlockRootFileBase]);
          if (!SD.exists(path)) {
            current_source_->sendResponse(command_byte, CE_SD_FILE_ERROR, "File not found");
            break;
          }
        } else {
          const char* name = sd_.patternName(idx);
          if (!name) {
            current_source_->sendResponse(command_byte, 1, "Pattern not found");
            break;
          }
          snprintf(path, sizeof(path), "%s/%s", AC::constants::pattern_dir, name);
        }
        blk_file_ = SD.open(path, FILE_READ);
        if (!blk_file_) {
          current_source_->sendResponse(command_byte, 1, "File open failed");
          break;
        }
        blk_idx_  = idx;
        blk_open_ = true;
      }
      const uint64_t size64 = blk_file_.size();
      if (size64 > 0xFFFFFFFFull) {   // the reply carries a u32 size
        endBlockRead();
        current_source_->sendResponse(command_byte, 1, "File too large");
        break;
      }
      const uint32_t file_size = (uint32_t)size64;
      if (offset > file_size) {
        endBlockRead();
        current_source_->sendResponse(command_byte, 1, "Offset past the end of the file");
        break;
      }
      uint8_t payload[kBlockHeaderBytes + kBlockMaxBytes];
      static_assert(3 + sizeof(payload) < AC::constants::byte_count_per_response_max,
                    "a 0x8C reply must fit one response frame");
      const uint16_t generation = sd_.generation();
      memcpy(payload,     &file_size,  sizeof(file_size));
      memcpy(payload + 4, &offset,     sizeof(offset));
      memcpy(payload + 8, &generation, sizeof(generation));
      memcpy(payload + 10, &idx,       sizeof(idx));
      const uint32_t left = file_size - offset;
      const size_t n = (left < want) ? (size_t)left : (size_t)want;
      if (n > 0) {
        if ((uint32_t)blk_file_.position() != offset && !blk_file_.seek(offset)) {
          endBlockRead();
          current_source_->sendResponse(command_byte, 1, "Seek failed");
          break;
        }
        const size_t rd = blk_file_.read(payload + kBlockHeaderBytes, n);
        if (rd != n) {
          endBlockRead();
          current_source_->sendResponse(command_byte, 1, "File read failed");
          break;
        }
      }
      blk_deadline_ = millis() + kBlockIdleMs;
      // The timeline keeps the request that opens the file, and every error.
      cmd_unrecorded = continuing;
      current_source_->sendResponse(command_byte, 0, payload, kBlockHeaderBytes + n);
      break;
    }

    case GET_PATTERN_FILE_CMD: {
      // [03 84 idx_lo idx_hi]  Response: [0x0A, 0, 0x84, size_b0..b7], then raw
      // bytes streamed asynchronously by serviceDownload() — see fixes 1-3 in
      // debug/issue-16-bulk-download-notes.md.
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display first");
        break;
      }
      if (dl_active_) {
        current_source_->sendResponse(command_byte, 1, "Download already in progress");
        break;
      }
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 84 idx_lo idx_hi]");
        break;
      }
      uint16_t idx;
      memcpy(&idx, buf + pos, sizeof(idx));
      if (idx == 0 || idx > sd_.patternCount()) {
        current_source_->sendResponse(command_byte, 1, "Index out of range");
        break;
      }
      // Mirror of the 0x85-side dl_idx_ guard: refuse downloading the one
      // file an active upload has open for write, rather than streaming a
      // torn half-written file under a status-0 header (point 8 symmetry).
      if (patternBusy(idx)) {
        current_source_->sendResponse(command_byte, 1, "Pattern is in use");
        break;
      }
      const char* name = sd_.patternName(idx);
      if (!name) {
        current_source_->sendResponse(command_byte, 1, "Pattern not found");
        break;
      }
      char path[sizeof(AC::constants::pattern_dir) + AC::constants::pattern_name_byte_count + 1];
      snprintf(path, sizeof(path), "%s/%s", AC::constants::pattern_dir, name);
      File f = SD.open(path, FILE_READ);
      if (!f) {
        current_source_->sendResponse(command_byte, 1, "File open failed");
        break;
      }
      uint32_t file_size = (uint32_t)f.size();
      // Send header: [0x0A, 0, 0x84, size_b0..b7] (8-byte uint64 LE; upper 4 bytes = 0)
      uint8_t size_buf[8] = {};
      memcpy(size_buf, &file_size, sizeof(file_size));
      current_source_->sendResponse(command_byte, 0, size_buf, sizeof(size_buf));
      // Hand off to serviceDownload() (driven from loop(), like serviceDisplay())
      // to stream the body one ~4 KB chunk per loop iteration instead of blocking
      // here for the whole file — the old version starved everything else in
      // loop() (TCP/USB command intake, display refresh, response flushing) for
      // as long as the transfer ran.
      dl_file_      = f;
      dl_source_    = current_source_;
      dl_idx_       = idx;
      dl_remaining_ = file_size;
      dl_deadline_  = millis() + kDownloadIdleTimeoutMs;
      dl_active_    = true;
      DBG_PRINTF("[cmd] get-pattern-file idx=%u name=%s size=%lu (async)\n",
                 (unsigned)idx, name, (unsigned long)file_size);
      break;
    }

    case DELETE_PATTERN_FILE_CMD: {
      // [03 86 idx_lo idx_hi]
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 86 idx_lo idx_hi]");
        break;
      }
      uint16_t idx;
      memcpy(&idx, buf + pos, sizeof(idx));
      // Refuse deleting the one file an active download/upload has open
      // (PR #27 review point 8) rather than racing it. A download degrades
      // gracefully if its file vanishes anyway, but refusing here avoids
      // silently stranding that client instead of just telling it no.
      if (patternBusy(idx)) {
        current_source_->sendResponse(command_byte, 1, "Pattern is in use");
        break;
      }
      uint8_t err = sd_.deletePattern(idx);
      if (err != CE_NONE) {
        current_source_->sendResponse(command_byte, err, "Delete failed");
        break;
      }
      // Deleting a lower-sorted pattern compacts the 1-based index space
      // (SdManager::removeAt), so shift the latched transfer indices down
      // with it — otherwise patternBusy()/the 0x85 dl_idx_ guard would keep
      // guarding the wrong pattern for the rest of the transfer. idx 0
      // (pattern.temp) doesn't live in the sorted array and shifts nothing;
      // idx == dl_idx_/ul_idx_ was already refused by patternBusy() above.
      if (idx >= 1) {
        if (dl_active_ && dl_idx_ > idx) --dl_idx_;
        if (ul_active_ && ul_idx_ > idx) --ul_idx_;
      }
      DBG_PRINTF("[cmd] delete-pattern-file idx=%u\n", (unsigned)idx);
      current_source_->sendResponse(command_byte, 0, "");
      break;
    }

    case PURGE_MEMORY_CMD: {
      // Formats the whole SD card (SdManager::purgeMemory() -> SD.format()),
      // so it's guarded like the other SD-writing commands (0x84/0x85/0xE0):
      // refuse while the display is running, since a format destroys
      // whatever pattern file Mode 2/3/4 might currently be reading, and the
      // format itself blocks this single-threaded loop for its full
      // duration anyway (display refresh can't run concurrently either way).
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display first");
        break;
      }
      // Same reasoning as DELETE_PATTERN_FILE_CMD above, but "all" has no
      // single index to check against, so refuse outright while any transfer
      // mechanism is active (PR #27 review point 8). ar_ included: wiping the
      // library mid-archive would zero-fill every remaining ZIP entry while
      // the client has already been promised a status-0 archive.
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "A transfer is in progress");
        break;
      }
      uint8_t err = sd_.purgeMemory();
      if (err != CE_NONE) {
        current_source_->sendResponse(command_byte, err, "Purge-memory failed");
        break;
      }
      DBG_PRINTF("[cmd] purge-memory\n");
      current_source_->sendResponse(command_byte, 0, "");
      break;
    }

    case GET_SD_ARCHIVE_CMD:
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display first");
        break;
      }
      if (ar_active_) {
        current_source_->sendResponse(command_byte, 1, "Archive already in progress");
        break;
      }
      // Mirror of the 0x85-during-archive guard: an archive reads every
      // pattern in the library, so starting one while an upload is rewriting
      // a pattern would silently bake torn file content into a status-0 ZIP.
      if (ul_active_) {
        current_source_->sendResponse(command_byte, 1, "Upload in progress");
        break;
      }
      handleGetSdArchive();
      break;

    case GET_FIRMWARE_INFO_CMD:
      handleGetFirmwareInfo();
      break;

    case G6_PROGRAM_PANEL_CMD:
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display before flashing a panel");
        break;
      }
      // Same rationale as the 0xE0 guard (PR #27 point 8): panel flashing
      // blocks loop() for several seconds reading /firmware/panel.bin + SPI
      // ISP, long enough to starve an in-flight transfer toward its idle
      // deadline. Refuse rather than interleave.
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      if (identity_.active()) {   // a reflash between two pages would mix two firmwares in one record
        current_source_->sendResponse(command_byte, 1, "Panel identity sweep in progress");
        break;
      }
      handleProgramPanel(cmd);
      break;

    case G6_VERIFY_PANEL_CMD:
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display before verifying a panel");
        break;
      }
      // Same rationale as G6_PROGRAM_PANEL_CMD above: multi-second blocking
      // SD + ISP work would starve an in-flight transfer.
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      handleVerifyPanel(cmd);
      break;

    case PANEL_INVENTORY_SCAN_CMD:
      if (claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 D0 action]");
        break;
      }
      handlePanelInventoryScan(buf[pos]);
      break;

    case GET_PANEL_INVENTORY_CMD:
      handleGetPanelInventory((claimed_len >= 2) ? buf[pos] : 0);
      break;

    case GET_DIAG_OUTPUT_CMD: {
      uint8_t val = g_dbg_on ? 1 : 0;
      current_source_->sendResponse(command_byte, 0, &val, 1);
      break;
    }

    case SET_SPI_CLOCK_CMD: {
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 C5 mhz_lo mhz_hi]");
        break;
      }
      uint16_t mhz;
      memcpy(&mhz, buf + pos, sizeof(mhz));
      spi_.setSpiClockMhz(mhz);  // clamps 1..30 internally
      uint16_t applied = spi_.getSpiClockMhz();
      uint8_t payload[2] = { (uint8_t)(applied), (uint8_t)(applied >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] set-spi-clock req=%u applied=%u MHz\n",
                 (unsigned)mhz, (unsigned)applied);
      break;
    }

    case GET_SPI_CLOCK_CMD: {
      uint16_t mhz = spi_.getSpiClockMhz();
      uint8_t payload[2] = { (uint8_t)(mhz), (uint8_t)(mhz >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case GET_ACTIVE_ROWS_CMD: {
      // [01 D2] -> [active rows, rows of this build, cols, source (0 default, 1 stored, 2 damaged record)]
      uint8_t payload[4] = { ArenaRows::rows(), ArenaRows::kMaxRows, ArenaRows::kCols, ArenaRows::source() };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case GET_PANEL_BANK_WINDOWS_CMD:
      if ((claimed_len != 2 && claimed_len != 3) || (claimed_len == 3 && buf[pos + 1] > G6::bank_page_identity)) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 DC panel] or [03 DC panel page], page 0..2");
        break;
      }
      handleGetPanelBankWindows(buf[pos], claimed_len == 3 ? buf[pos + 1] : 0);
      break;

    case SET_PANEL_TRIG_WINDOWS_CMD:
    case SET_PANEL_INFO_CMD: {
      // 0xDF takes an optional 13th byte: the trigger-edge flags (bit0 = rising).
      const bool with_flags = command_byte == SET_PANEL_TRIG_WINDOWS_CMD && claimed_len == 13;
      if (claimed_len != 12 && !with_flags) {
        current_source_->sendResponse(command_byte, 1,
                                      command_byte == SET_PANEL_TRIG_WINDOWS_CMD
                                          ? "Expected [0C DF first last action 4 x u16 ns] or [0D DF ... flags]"
                                          : "Expected [0C D9 first last action type u16 serial u32 date u16]");
        break;
      }
      handleSetPanelRecord(command_byte, buf + pos, with_flags ? buf[pos + 11] : 0);
      break;
    }

    case GET_PANEL_IDENTITY_CMD: {
      // [01 DE] sweep summary, [02 DE panel] one panel's record (src/PanelIdentity.h). No panel traffic.
      uint8_t out[PanelIdentity::kRecordBytes];
      if (claimed_len == 1) {
        current_source_->sendResponse(command_byte, 0, out, identity_.summary(out));
      } else if (claimed_len == 2 && buf[pos] <= ArenaRows::panels() && identity_.record(buf[pos], out)) {
        current_source_->sendResponse(command_byte, 0, out, PanelIdentity::kRecordBytes);
      } else {
        current_source_->sendResponse(command_byte, 1, "Expected [01 DE] or [02 DE panel]");
      }
      break;
    }

    case SET_PANEL_BANK_WINDOWS_CMD:
      if (claimed_len != 13) {
        current_source_->sendResponse(command_byte, 1,
                                      "Expected [0D DD first last action mode 4 x u16 ns]");
        break;
      }
      handleSetPanelBankWindows(buf + pos);
      break;

    case GET_PANEL_DIAG_CMD:
      if (claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 D6 panel]");
        break;
      }
      handleGetPanelDiag(buf[pos]);
      break;

#ifdef BENCH_PANEL_RAW
    case PANEL_RAW_CMD: {
      // Feature bit 19 (commands.h): [n D7 panel read_len msg...].
      const uint8_t panel = claimed_len >= 4 ? buf[pos] : 0;
      const uint8_t read_len = claimed_len >= 4 ? buf[pos + 1] : 0;
      const size_t msg_len = claimed_len >= 4 ? (size_t)claimed_len - 3 : 0;
      if (msg_len < 1 || msg_len > 32 || read_len > 32 || panel < 1 || panel > ArenaRows::panels()) {
        current_source_->sendResponse(command_byte, 1, "Expected [n D7 panel read_len msg(1..32)]");
        break;
      }
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE, "Stop display first");
        break;
      }
      if (inventory_.fingerprintActive() || identity_.active()) {
        current_source_->sendResponse(command_byte, 1, "Panel fingerprint or identity sweep in progress");
        break;
      }
      uint8_t raw[32] = {0};
      if (!isp_.panelRaw((uint8_t)(panel - 1), buf + pos + 2, msg_len, raw, read_len)) {
        current_source_->sendResponse(command_byte, 1, "panel not addressable");
        break;
      }
      // The message may have changed what the panel stores (tables, label):
      // the identity read earlier no longer describes it for certain.
      identity_.forget(panel, panel);
      current_source_->sendResponse(command_byte, 0, raw, read_len);
      break;
    }
#endif

#ifdef LED_SCAN_ENABLED
    case GET_LED_SCAN_CMD: {
      // Feature bit 18 (commands.h): [01 DA] status, [03 DA panel row] one row of results.
      static_assert(led_scan_present, "feature bit 18 must be set in every build that has the LED scan");
      uint8_t out[LedScan::kRowBytes];
      static_assert(LedScan::kStatusBytes <= LedScan::kRowBytes, "reply buffer");
      if (claimed_len == 1) {
        current_source_->sendResponse(command_byte, 0, out, LedScan::status(out));
      } else if (claimed_len == 3 && LedScan::row(buf[pos], buf[pos + 1], out)) {
        current_source_->sendResponse(command_byte, 0, out, LedScan::kRowBytes);
      } else {
        current_source_->sendResponse(command_byte, 1, "Expected [01 DA] or [03 DA panel row]");
      }
      break;
    }
    case LED_SCAN_CMD: {
      // Feature bit 18 (commands.h): [02 DB 00] stop, [04..08 DB mode first last hold lit dark settle] start.
      const char *err = nullptr;
      if (claimed_len == 2 && buf[pos] == 0) {
        LedScan::stop(isp_);
      } else if (claimed_len >= 4 && claimed_len <= 8) {
        uint8_t arg[7] = {0};
        for (uint8_t i = 0; i + 1 < claimed_len; ++i) arg[i] = buf[pos + i];
        if (state_ != ArenaState::ALL_OFF) {
          current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE, "Stop display first");
          break;
        }
        // Also refused while the start-up panel scan is still due: it would end the
        // scan a few seconds later, with no error code (LedScanGate.h).
        err = LedScanGate::startRefusal(late_boot_blank_pending_, inventory_.fingerprintActive(), identity_.active());
        if (!err) err = LedScan::start(arg[0], arg[1], arg[2], arg[3], arg[4], arg[5], arg[6]);
      } else {
        err = "Expected [02 DB 00] or [04..08 DB mode first last hold lit dark settle]";
      }
      if (err) { current_source_->sendResponse(command_byte, 1, err); break; }
      uint8_t out[LedScan::kStatusBytes];
      current_source_->sendResponse(command_byte, 0, out, LedScan::status(out));
      break;
    }
#endif

    case GET_PANEL_REPLY_STATS_CMD: {
      // [01 D4] summary, [02 D4 panel] one panel (1-based). Layout at handleGetPanelReplyStats.
      if (claimed_len != 1 && claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [01 D4] or [02 D4 panel]");
        break;
      }
      if (claimed_len == 2 && (buf[pos] < 1 || buf[pos] > PanelReply::kPanels)) {
        current_source_->sendResponse(command_byte, 1, "Panel number out of range");
        break;
      }
      handleGetPanelReplyStats(command_byte, claimed_len == 2, claimed_len == 2 ? buf[pos] : 0);
      break;
    }

    case GET_PANEL_TAIL_CMD: {
      // [01 D8] every panel, [02 D8 panel] one panel (1-based). Layout at
      // handleGetPanelTail. Reads the controller's memory only: no panel
      // traffic, allowed in every state.
      if (claimed_len != 1 && claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [01 D8] or [02 D8 panel]");
        break;
      }
      if (claimed_len == 2 && (buf[pos] < 1 || buf[pos] > PanelReply::kPanels)) {
        current_source_->sendResponse(command_byte, 1, "Panel number out of range");
        break;
      }
      handleGetPanelTail(command_byte, claimed_len == 2, claimed_len == 2 ? buf[pos] : 0);
      break;
    }

    case SET_PANEL_REPLY_CHECK_CMD: {
      // [02 D5 flags] bit0 = check panel replies, bit1 = clear the counters.
      // [03 D5 flags period] also sets the temperature log period per panel
      // in 100 ms units (PanelReply.h "REPLY TAIL"): 10 = 1 Hz (boot default),
      // 1 = 10 Hz, 0 = on change.
      // The 2-byte form leaves the period as it is. Allowed while the display
      // runs: it changes no frame, only what is received, counted and logged.
      if ((claimed_len != 2 && claimed_len != 3) || (buf[pos] & ~0x03) != 0) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 D5 flags] or [03 D5 flags period], flags bit0 check, bit1 clear");
        break;
      }
      if (claimed_len == 3) PanelReply::setTailTempPeriod(buf[pos + 1]);
      // The check runs in the send interrupts: change it between two panel
      // pairs. (Blocking builds: nothing is on the wire here.)
      spi_.holdSend(true);
      const bool on = (buf[pos] & 0x01) != 0;
      if (on != PanelReply::enabled()) PanelReply::setEnabled(on);
      if (buf[pos] & 0x02) PanelReply::clearCounters();
      spi_.holdSend(false);
      handleGetPanelReplyStats(command_byte, false, 0);
      break;
    }

    case SET_ACTIVE_ROWS_CMD: {
      // [02 D3 rows] — store how many panel rows this controller drives; 0 =
      // erase the setting
      // (ArenaRows.h). Geometry changes under a running display or an SD
      // transfer are refused; the EEPROM write can block for milliseconds.
      if (claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 D3 rows]");
        break;
      }
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display before changing the active rows");
        break;
      }
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      // rows = 0 erases the stored setting (back to all rows of the build).
      const uint8_t panels_before = ArenaRows::panels();
      const char *err = buf[pos] == 0 ? ArenaRows::clear() : ArenaRows::store(buf[pos]);
      if (err) {
        current_source_->sendResponse(command_byte, 1, err);
        break;
      }
      // Nothing validated or buffered under the old geometry may be reused:
      // openPattern() would otherwise hand back a pattern whose header was
      // checked against the previous row count.
      sd_.closePattern();
      invalidateFrameBuf();
#ifdef PERF_ASYNC_FRAME
      // A refresh rate set with 0x16 was checked against the old panel count.
      // One that the new count cannot send (fewer ticks per frame than panel
      // pairs) is dropped here, back to the operating mode's rate, so the
      // next display start cannot fail on it.
      if (refresh_rate_explicit_ &&
          !Spread::rate_valid(metronome_hz, refresh_rate_hz_, SpiManager::pairsFor(ArenaRows::panels()))) {
        refresh_rate_explicit_ = false;
        refresh_rate_hz_ = defaultRefreshFor(block_byte_count_);
      }
#endif
      // A row that comes back into use was last addressed an unknown time ago:
      // its panels' first replies are not judged (PanelReply.h).
      spi_.holdSend(true);   // the display is stopped: nothing is on the wire; kept for the rule "between two pairs"
      PanelReply::forgetAll();
      spi_.holdSend(false);
      // A different panel set: the inventory is void until a host rescans
      // (0xD0). A command that leaves the rows as they were keeps it.
      if (ArenaRows::panels() != panels_before) { inventory_.invalidate(); identity_.clear(); }
      uint8_t payload[4] = { ArenaRows::rows(), ArenaRows::kMaxRows, ArenaRows::kCols, ArenaRows::source() };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] set-active-rows %u of %u\n", (unsigned)ArenaRows::rows(), (unsigned)ArenaRows::kMaxRows);
      break;
    }

    case SET_PATTERN_ID_CMD: {
      // [03, 0x03, id_lo, id_hi] — load a 1-based pattern ID into SHOW_FRAME
      // (Mode 3) parked at frame 0, without starting auto-advance.
      // Pairs with SET_FRAME_POSITION (0x70) for clean G4-style frame addressing.
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 03 id_lo id_hi]");
        break;
      }
      uint16_t pattern_id;
      memcpy(&pattern_id, buf + pos, sizeof(pattern_id));
      // Same guard as handleTrialParams (PR #27 review point 8): this starts
      // a display via sd_.openPattern(), an SD read mid-transfer otherwise.
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      trial_range_param_ = G6::trial_range_stored;  // 0x03 declares no per-trial range: the stored byte (#33)
      if (!enterPatternMode(ArenaState::SHOW_FRAME, pattern_id, 0, 0, 0, 0)) {
        current_source_->sendResponse(command_byte, 1, loadFailedText("SET_PATTERN_ID"));
        break;
      }
      uint8_t payload[2] = { (uint8_t)pattern_id, (uint8_t)(pattern_id >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] set-pattern-id id=%u frames=%u\n",
                 (unsigned)pattern_id_, (unsigned)frame_count_);
      break;
    }

    case SYSTEM_RESET_CMD:
      // Ack first so the host receives confirmation before the USB/TCP link drops.
      current_source_->sendResponse(command_byte, 0, "rebooting");
      net_.flushResponses();
      serial_.flushResponses();
      delay(10);
      // Stop the refresh and never return: SYSRESETREQ takes effect a few µs
      // after the write, long enough for loop() to start the next frame, which
      // the reset then truncated on panel set 0 (PE03 on those two panels).
      spi_.disarmRefreshTimer();
      // A non-blocking frame may still be on the wire: let it finish (the
      // disarm sends its rest one pair per tick, under 4 ms; a blocking
      // build's longest frame takes about 35 ms), but reset in any case.
      for (uint32_t t0 = millis(); spi_.frameInFlight() && (uint32_t)(millis() - t0) < 100; ) {}
      SCB_AIRCR = 0x05FA0004;  // ARM AIRCR SYSRESETREQ
      __asm__ volatile("dsb" ::: "memory");
      for (;;) {}

    case GET_DIGITAL_OUT_CMD: {
      uint8_t state1 = digitalRead(do1_data_pin) ? 1 : 0;
      uint8_t state2 = digitalRead(do2_data_pin) ? 1 : 0;
      uint8_t payload[2] = { state1, state2 };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] get-digital-out do1=%u do2=%u\n",
                 (unsigned)state1, (unsigned)state2);
      break;
    }

    case SET_TELEMETRY_CMD:
      handleSetTelemetry(cmd);
      break;

    case GET_TELEMETRY_BLOCK_CMD:
      handleGetTelemetryBlock(cmd);
      break;

    case SET_DIGITAL_OUT_CMD: {
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 AA channel state]");
        break;
      }
      uint8_t channel = buf[pos++];
      uint8_t state   = buf[pos];
      if (channel == 3 || channel == 4) {
        // Digital IO 3/4: outputs only as a pair (SET_DIO34 mode 1). No
        // auto-promote: flipping the shared direction line would also turn
        // the other port, which may be a logged input, into an output.
        const char *err = DioPair::setOutput(channel, state != 0);
        current_source_->sendResponse(command_byte, err ? 1 : 0, err ? err : "");
        break;
      }
      if (channel != 1 && channel != 2) {
        current_source_->sendResponse(command_byte, 1, "channel must be 1 to 4");
        break;
      }
      // Role gate (#135): an `off` (unconfigured) port auto-promotes to
      // out_programmable — bare bench pokes keep working. A port explicitly
      // configured as in_trigger or out_debug_framescan REFUSES: flipping its
      // direction here would silently destroy the trigger route / scan gate
      // (the pre-role firmware did exactly that on channel 2).
      DioRole role = dio_role_[channel - 1];
      if (role == DioRole::kOff) {
        applyDioRole(channel, DioRole::kOutProgrammable);
        role = DioRole::kOutProgrammable;
      }
      if (role != DioRole::kOutProgrammable) {
        char msg[96];
        snprintf(msg, sizeof(msg),
                 "Digital IO %u role is %s - SET_DIO_ROLE (0xAC) it to out_programmable first",
                 (unsigned)channel, dioRoleName(role));
        current_source_->sendResponse(command_byte, 1, msg);
        break;
      }
      digitalWrite(channel == 1 ? do1_data_pin : do2_data_pin, state ? HIGH : LOW);
      current_source_->sendResponse(command_byte, 0, "");
      DBG_PRINTF("[cmd] set-digital-out ch=%u state=%u\n",
                 (unsigned)channel, (unsigned)state);
      break;
    }

    case SET_DIO_ROLE_CMD: {
      // [03 AC port role] — see DioRole in CommandProcessor.h. Explicit role
      // changes are the ONLY way into in_trigger / out_debug_framescan.
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 AC port role]");
        break;
      }
      uint8_t port = buf[pos++];
      uint8_t role = buf[pos];
      if (port != 1 && port != 2) {
        current_source_->sendResponse(command_byte, 1, "port must be 1 or 2");
        break;
      }
      if (role > 3) {
        current_source_->sendResponse(
            command_byte, 1,
            "role must be 0=off 1=in_trigger 2=out_programmable 3=out_debug_framescan");
        break;
      }
      applyDioRole(port, (DioRole)role);
      current_source_->sendResponse(command_byte, 0, "");
      break;
    }

    case SET_DIO34_CMD: {
      // [03 AE mode edges] — see src/DioPair.h.
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 AE mode edges]");
        break;
      }
      uint8_t mode  = buf[pos++];
      uint8_t edges = buf[pos];
      const char *err = DioPair::configure(mode, edges);
      current_source_->sendResponse(command_byte, err ? 1 : 0, err ? err : "");
      DBG_PRINTF("[cmd] set-dio34 mode=%u edges=0x%02X %s\n",
                 (unsigned)mode, (unsigned)edges, err ? err : "ok");
      break;
    }

    case GET_DIO34_CMD: {
      // [01 AF] → [flags, mode, edges, level3, level4, overflow_episodes u16 LE]
      // flags: bit0 present, bit1 edges are being recorded (telemetry events on)
      uint16_t ov = DioPair::overflowEpisodes();
      uint8_t flags = (uint8_t)((DioPair::present() ? DioPair::kFlagPresent : 0) |
                                (DioPair::present() && Telemetry::enabled() ? DioPair::kFlagRecording : 0));
      uint8_t payload[7] = {
          flags, DioPair::mode(), DioPair::edges(),
          DioPair::level(3), DioPair::level(4), (uint8_t)ov, (uint8_t)(ov >> 8),
      };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case SET_DIO34_PWM_CMD: {
      // [02 92 timeout_s], [04 92 channel duty u16], [05 92 period_us u32] or
      // [08 92 channel duty u16 period_us u32] - see src/DioPair.h "PWM".
      // Everything is checked, then applied in one step (DioPair::setPwm).
      if (claimed_len == 2) {   // [02 92 timeout_s]: host timeout, 0 = off
        DioPair::setPwmTimeout(buf[pos]);
        sendDio34Pwm(command_byte);
        break;
      }
      if (claimed_len != 4 && claimed_len != 5 && claimed_len != 8) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 92 timeout], [04 92 channel duty16], [05 92 period32] or [08 92 channel duty16 period32]");
        break;
      }
      const bool has_duty   = claimed_len != 5;
      const bool has_period = claimed_len != 4;
      const uint8_t *q = buf + pos;
      uint8_t  channel = 0;
      uint16_t duty = 0;
      uint32_t period = 0;
      if (has_duty) {
        channel = q[0];
        duty = (uint16_t)(q[1] | (q[2] << 8));
        q += 3;
      }
      if (has_period) period = (uint32_t)q[0] | ((uint32_t)q[1] << 8) | ((uint32_t)q[2] << 16) | ((uint32_t)q[3] << 24);
      const char *err = DioPair::setPwm(has_duty, channel, duty, has_period, period);
      if (err) {
        current_source_->sendResponse(command_byte, 1, err);
        break;
      }
      sendDio34Pwm(command_byte);
      break;
    }

    case GET_DIO34_PWM_CMD:
      sendDio34Pwm(command_byte);
      break;

    case GET_POWER_INPUT_CMD: {
      // [01 9B] → status record; [02 9B 01] → raw FUSB302 registers; [02 9B 02] → IMON window average. See src/PowerInput.h.
      if (!PowerInput::compiledIn()) {
        current_source_->sendResponse(command_byte, 1, "No power-input hardware on this variant");
        break;
      }
      uint8_t payload[PowerInput::kStatusBytesMax];
      if (claimed_len == 2 && buf[pos] == 1) {
        uint8_t n = PowerInput::registers(payload);
        if (n == 0) current_source_->sendResponse(command_byte, 1, "No FUSB302, or I2C error");
        else current_source_->sendResponse(command_byte, 0, payload, n);
        break;
      }
      if (claimed_len == 2 && buf[pos] == 2) {
        current_source_->sendResponse(command_byte, 0, payload, PowerInput::window(payload));
        break;
      }
      if (claimed_len == 2 && buf[pos] == 3) {
        uint8_t trace[PowerInput::kTraceBytesMax];
        current_source_->sendResponse(command_byte, 0, trace, PowerInput::traceDump(trace));
        break;
      }
      if (claimed_len != 1) {
        current_source_->sendResponse(command_byte, 1, "Expected [01 9B], [02 9B 01], [02 9B 02] or [02 9B 03]");
        break;
      }
      current_source_->sendResponse(command_byte, 0, payload, PowerInput::status(payload));
      break;
    }

    case SET_POWER_INPUT_CMD: {
      // [len 9A action args] — see commands.h. Reply: the status record.
      if (!PowerInput::compiledIn()) {
        current_source_->sendResponse(command_byte, 1, "No power-input hardware on this variant");
        break;
      }
      const char *err = "Expected [02 9A 00] | [03 9A 00 A5] | [02 9A 01] | [04 9A 01 ma] | [05 9A 02 pos ma] | [03 9A 03 A5]";
      uint8_t action = (claimed_len >= 2) ? buf[pos] : 0xFF;
      if (action == 0 && (claimed_len == 2 || (claimed_len == 3 && buf[pos + 1] == 0xA5))) {
        err = PowerInput::pdStop(claimed_len == 3);
      } else if (action == 1 && (claimed_len == 2 || claimed_len == 4)) {
        uint16_t ma = (claimed_len == 4) ? (uint16_t)(buf[pos + 1] | (buf[pos + 2] << 8))
                                         : PowerInput::kDefaultMaxMa;
        err = PowerInput::pdStart(ma);
      } else if (action == 2 && claimed_len == 5) {
        err = PowerInput::pdRequest(buf[pos + 1], (uint16_t)(buf[pos + 2] | (buf[pos + 3] << 8)));
      } else if (action == 3 && claimed_len == 3 && buf[pos + 1] == 0xA5) {
        err = PowerInput::pdHardReset();
      }
      if (err) {
        current_source_->sendResponse(command_byte, 1, err);
        break;
      }
      uint8_t payload[PowerInput::kStatusBytesMax];
      current_source_->sendResponse(command_byte, 0, payload, PowerInput::status(payload));
      break;
    }

    case GET_DIO_ROLE_CMD: {
      // [01 AD] → [role1, level1, role2, level2]. `level` is a live read of
      // the data pin: the driven latch in output roles, the BNC level (through
      // the translator) in input roles — a free trigger-line readback.
      uint8_t payload[4] = {
          (uint8_t)dio_role_[0], (uint8_t)(digitalRead(do1_data_pin) ? 1 : 0),
          (uint8_t)dio_role_[1], (uint8_t)(digitalRead(do2_data_pin) ? 1 : 0),
      };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] get-dio-role p1=%s/%u p2=%s/%u\n",
                 dioRoleName(dio_role_[0]), (unsigned)payload[1],
                 dioRoleName(dio_role_[1]), (unsigned)payload[3]);
      break;
    }

    case SET_AO_VOLTAGE_CMD: {
      if (claimed_len != 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [03 A0 mv_lo mv_hi]");
        break;
      }
      uint16_t mv;
      memcpy(&mv, buf + pos, sizeof(mv));
      if (mv > 5000) {
        current_source_->sendResponse(command_byte, 1, "mv out of range (0-5000)");
        break;
      }
      if (ao_mode_ != 0) {
        current_source_->sendResponse(
            command_byte, 1, "AO is in frame_number mode - SET_AO_MODE (0xA3) 0 first");
        break;
      }
      if (!writeDacMv(mv)) {
        current_source_->sendResponse(command_byte, 1, "I2C write failed");
        break;
      }
      ao_lut_len_ = 0;  // stop any active LUT playback
      uint8_t payload[2] = { (uint8_t)(mv), (uint8_t)(mv >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] set-ao-voltage mv=%u\n", (unsigned)mv);
      break;
    }

    case SET_AO_MODE_CMD: {
      // [02 A3 mode] — 0 = programmable (0xA0/0xA2), 1 = frame_number: the
      // DAC tracks the SD-pattern frame index, 0 V = frame 0 .. 5 V = last
      // frame (normalized per pattern; updated in loadFrame, Modes 2/3/4).
      if (claimed_len != 2) {
        current_source_->sendResponse(command_byte, 1, "Expected [02 A3 mode]");
        break;
      }
      uint8_t new_mode = buf[pos];
      if (new_mode > 1) {
        current_source_->sendResponse(command_byte, 1,
                                      "mode must be 0 (programmable) or 1 (frame_number)");
        break;
      }
      ao_mode_ = new_mode;
      dropFrameCache();  // next 0x70 re-runs loadFrame's output derivation (SD fast path B)
      if (ao_mode_ == 1) {
        ao_lut_len_ = 0;  // frame_number owns the DAC — stop LUT playback
        // Reflect the current position immediately if a pattern is open.
        if (frame_count_ > 1) {
          writeDacMv((uint16_t)((uint32_t)cur_frame_index_ * 5000 / (frame_count_ - 1)));
        } else if (frame_count_ == 1) {
          writeDacMv(0);
        }
      }
      current_source_->sendResponse(command_byte, 0, "");
      DBG_PRINTF("[cmd] set-ao-mode %u\n", (unsigned)ao_mode_);
      break;
    }

    case GET_ANALOG_IN_CMD: {
      // [01 A4] → [ain1 int16 LE mV, ain2 int16 LE mV, flags u8]. Both BNCs
      // ("Analog In 1 (±10V)" on D14, "Analog In 2 (±10V)" on D15; connector
      // designators per board are in constants.h) share the
      // OPA2277 front-end mapping ±10 V → 0..3.3 V at the ADC, midscale = 0 V —
      // the same math Mode 4 uses (ainVoltsFromRaw). The trailing flags byte
      // (F1) tells the host the raw scale and, once F2 lands, whether a
      // per-board calibration is applied; pre-F1 hosts read 4 bytes and ignore
      // it. A single averaged read (adc_averaging) — a bench readout, not a
      // precision measurement until calibrated.
      // With the background sampler running (AinSampler.h) the value is its
      // latest lightly filtered sample and nothing is converted here; the
      // over-range test uses the latest single conversion.
      int16_t mv[2];
      uint8_t flags = ainFlags();
      AinSampler::Latest latest;
      const bool sampled = AinSampler::latest(latest);
      // Sampler running but no sample pair yet (the first 1.5 ms after a
      // start): wait for it instead of converting next to the interrupt.
      if (!sampled && AinSampler::running()) {
        current_source_->sendResponse(command_byte, 1, "analog-in sampler starting: try again");
        break;
      }
      int direct[2] = {0, 0};
      if (!sampled && !(ainReadDirect(0, direct[0]) && ainReadDirect(1, direct[1]))) {
        current_source_->sendResponse(command_byte, 1, "analog in: a converter gave no reading");
        break;
      }
      for (int i = 0; i < 2; ++i) {
        const int raw = sampled ? (int)latest.raw[i] : direct[i];
        // At an end of the ADC range the input is clipped (an open input reads
        // +10 V, above the +9.8 V the front end can pass): tell the host.
        // Tested on the lowest and highest single conversion behind the
        // value: a mean of a millisecond hides one clipped conversion.
        const int lo = sampled ? (int)latest.lo[i] : raw;
        const int hi = sampled ? (int)latest.hi[i] : raw;
        if (lo <= (int)ain_over_range_guard_counts ||
            hi >= (int)adc_full_scale_counts - (int)ain_over_range_guard_counts) {
          flags |= (i == 0) ? ain_flag_ch1_over_range : ain_flag_ch2_over_range;
        }
        // Clamp into the int16 wire field so an extreme value saturates, not wraps.
        float v = sampled ? ainMvX16((uint8_t)(i + 1), (float)latest.filt_x16[i])
                          : ainMv((uint8_t)(i + 1), raw);
        if (v > 32767.0f) v = 32767.0f;
        if (v < -32768.0f) v = -32768.0f;
        mv[i] = (int16_t)lroundf(v);
      }
      uint8_t payload[5] = {
          (uint8_t)((uint16_t)mv[0]), (uint8_t)((uint16_t)mv[0] >> 8),
          (uint8_t)((uint16_t)mv[1]), (uint8_t)((uint16_t)mv[1] >> 8),
          flags,
      };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] get-analog-in ain1=%d mV ain2=%d mV flags=0x%02x\n",
                 (int)mv[0], (int)mv[1], (unsigned)flags);
      break;
    }

    case GET_ANALOG_IN_RAW_CMD: {
      // [01 A5] → [raw1 u16 LE][raw2 u16 LE] — one averaged conversion each, the
      // counts the calibration UI shows next to the mV so a user can see the
      // points being sampled.
      // With the background sampler running: its latest single conversions
      // (metronome builds: the latest 1 ms means).
      uint16_t r1, r2;
      AinSampler::Latest latest;
      if (AinSampler::latest(latest)) {
        r1 = latest.raw[0];
        r2 = latest.raw[1];
      } else if (AinSampler::running()) {
        current_source_->sendResponse(command_byte, 1, "analog-in sampler starting: try again");
        break;
      } else {
        int d1 = 0, d2 = 0;
        if (!(ainReadDirect(0, d1) && ainReadDirect(1, d2))) {
          current_source_->sendResponse(command_byte, 1, "analog in: a converter gave no reading");
          break;
        }
        r1 = (uint16_t)d1;
        r2 = (uint16_t)d2;
      }
      uint8_t payload[4] = { (uint8_t)r1, (uint8_t)(r1 >> 8), (uint8_t)r2, (uint8_t)(r2 >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      break;
    }

    case GET_ANALOG_CAL_CMD: {
      // [01 A7] → the calibration record (see ainCalReply).
      ainCalReply(command_byte);
      break;
    }

    case SET_ANALOG_CAL_CMD: {
      // [len A6 ch action args] — two driven points per channel + deadband
      // (constants.h § ai_cal, docs/analog-calibration.md). The host applies a
      // known voltage and sends its meter reading with a sample action; the
      // controller samples and holds the point in RAM. Commit checks the pair
      // and stores it once, so an interrupted calibration leaves the stored
      // record in force. The controller owns the record because Mode 4 runs here.
      if (claimed_len < 3) {
        current_source_->sendResponse(command_byte, 1, "Expected [len A6 ch action args]");
        break;
      }
      // Inactive-state operation, like every other SD-writing command: it samples
      // the very input Mode 4 is following (blocking for 200 ms), mutates the
      // record the control loop reads on every sample, and writes EEPROM + SD.
      if (state_ != ArenaState::ALL_OFF) {
        current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                      "Stop display before analog calibration");
        break;
      }
      if (dl_active_ || ul_active_ || ar_active_) {
        current_source_->sendResponse(command_byte, 1, "SD transfer in progress");
        break;
      }
      uint8_t ch     = buf[pos++];
      uint8_t action = buf[pos++];
      if (ch != 1 && ch != 2) {
        current_source_->sendResponse(command_byte, 1, "ch must be 1 or 2");
        break;
      }
      AinCalChannel &c = ain_cal_.ch[ch - 1];
      const uint8_t pin = (ch == 1) ? mode4_ain_pin : ain2_pin;
      bool save = false;
      bool replied = false;
      const AinCalChannel before = c;                       // restored if the save fails
      const uint8_t pending_before = ain_pending_mask_[ch - 1];
      switch (action) {
        case ai_cal_action_sample_a:
        case ai_cal_action_sample_b: {
          if (claimed_len < 5) {
            current_source_->sendResponse(command_byte, 1, "sample needs the applied voltage [mv_lo mv_hi]");
            return;
          }
          int16_t mv = (int16_t)((uint16_t)buf[pos] | ((uint16_t)buf[pos + 1] << 8));
          const uint8_t pt = (action == ai_cal_action_sample_b) ? 1 : 0;
          // A new sample replaces the held point; if it is refused, nothing is
          // held for this point, so an older sample cannot be committed by mistake.
          ain_pending_mask_[ch - 1] &= (uint8_t)~(1u << pt);
          AinSampleStats st;
          AinSampler::pause();    // the calibration converts on the ADC itself
          const bool converted = ainSampleStats(pin, st);
          AinSampler::resume();
          if (!converted) {
            current_source_->sendResponse(command_byte, 1, "the converter of this input did not answer: point not taken");
            return;
          }
          if (st.min < ai_cal_clip_guard_counts ||
              st.max > (uint16_t)(adc_full_scale_counts - ai_cal_clip_guard_counts)) {
            // At or near an end of the ADC range the mean is biased (an open
            // input, or more than about +9.5 V, clips at full scale).
            char msg[72];
            snprintf(msg, sizeof(msg), "input clipped (min %u max %u counts): point not taken",
                     (unsigned)st.min, (unsigned)st.max);
            current_source_->sendResponse(command_byte, 1, msg);
            return;
          }
          ain_pending_[ch - 1][pt].raw_x16 = st.mean_x16;
          ain_pending_[ch - 1][pt].mv = mv;
          ain_pending_mask_[ch - 1] |= (uint8_t)(1u << pt);
          uint8_t r[ai_cal_sample_reply_byte_count] = {
              ch, pt,
              (uint8_t)st.mean_x16, (uint8_t)(st.mean_x16 >> 8),
              (uint8_t)st.sd_x16,   (uint8_t)(st.sd_x16 >> 8),
              (uint8_t)st.min,      (uint8_t)(st.min >> 8),
              (uint8_t)st.max,      (uint8_t)(st.max >> 8),
              (uint8_t)st.n,        (uint8_t)(st.n >> 8),
          };
          current_source_->sendResponse(command_byte, 0, r, sizeof(r));
          DBG_PRINTF("[cmd] set-analog-cal ch=%u point %c = %d mV at %u/16 counts (sd %u/16)\n",
                     (unsigned)ch, pt ? 'B' : 'A', (int)mv, (unsigned)st.mean_x16, (unsigned)st.sd_x16);
          replied = true;
          break;
        }
        case ai_cal_action_commit: {
          // [len A6 ch 03 (time u32 (method))]: the method byte follows the time,
          // so a host that names a method sends the time too (0 = none). Any
          // other length is a malformed frame, not an undated commit.
          if (claimed_len != 3 && claimed_len != 7 && claimed_len != 8) {
            current_source_->sendResponse(command_byte, 1,
                                          "commit takes nothing, [time u32] or [time u32, method]");
            return;
          }
          const uint8_t method = (claimed_len >= 8) ? buf[pos + 4] : ai_cal_method_driven;
          if (method != ai_cal_method_driven && method != ai_cal_method_ao_meter &&
              method != ai_cal_method_ao_commanded) {
            current_source_->sendResponse(command_byte, 1, ai_cal_bad_method_text);
            return;
          }
          if (ain_pending_mask_[ch - 1] != 0x03) {
            current_source_->sendResponse(command_byte, 1, "commit needs both points sampled (A and B)");
            return;
          }
          const AinCalPoint &a = ain_pending_[ch - 1][0];
          const AinCalPoint &b = ain_pending_[ch - 1][1];
          if (const char *why = ainCalPairProblem(a, b, method)) {
            current_source_->sendResponse(command_byte, 1, why);
            return;
          }
          c.p[0] = a;
          c.p[1] = b;
          c.valid = method;   // nonzero = calibrated; the value says how
          c.unix_time = 0;
          if (claimed_len >= 7) {
            c.unix_time = (uint32_t)buf[pos] | ((uint32_t)buf[pos + 1] << 8) |
                          ((uint32_t)buf[pos + 2] << 16) | ((uint32_t)buf[pos + 3] << 24);
          }
          ain_pending_mask_[ch - 1] = 0;
          save = true;
          break;
        }
        case ai_cal_action_discard:
          ain_pending_mask_[ch - 1] = 0;
          break;
        case ai_cal_action_set_deadband: {
          if (claimed_len < 5) {
            current_source_->sendResponse(command_byte, 1, "deadband needs [mv_lo mv_hi]");
            return;
          }
          uint16_t mv = (uint16_t)buf[pos] | ((uint16_t)buf[pos + 1] << 8);
          if (mv > ai_cal_deadband_max_mv) {
            current_source_->sendResponse(command_byte, 1, "deadband must be 0..2000 mV");
            return;
          }
          c.deadband_mv = mv;
          save = true;
          break;
        }
        case ai_cal_action_clear:
          c.valid = 0;
          c.p[0] = AinCalPoint{};
          c.p[1] = AinCalPoint{};
          c.unix_time = 0;
          ain_pending_mask_[ch - 1] = 0;
          save = true;
          break;
        default:
          current_source_->sendResponse(
              command_byte, 1, "action: 0/1 sample A/B, 2 deadband, 3 commit, 4 discard, 0xFF clear");
          return;
      }
      if (save) {
        // The record's byte names the converter of the Analog In 2 points. It
        // becomes this build's only when this save replaces or clears those
        // points (constants.h, ai_cal_byte_to_save): a deadband or an Analog
        // In 1 calibration leaves "repeat the calibration of Analog In 2" set.
        const uint8_t byte_before = ain_cal_.adc_bits;
        const bool ch2_new = ch == 2 && (action == ai_cal_action_commit || action == ai_cal_action_clear);
        ain_cal_.adc_bits = ai_cal_byte_to_save(byte_before, ai_cal_adc_tag, ain_cal_.ch[1].valid != 0, ch2_new);
        if (!ainCalSave()) {
          // Nothing changes on a failed save: the calibration in force and the
          // held points stay as they were, so the host can retry.
          c = before;
          ain_cal_.adc_bits = byte_before;
          ain_pending_mask_[ch - 1] = pending_before;
          current_source_->sendResponse(command_byte, 1, "EEPROM write failed");
          return;
        }
      }
      if (replied) break;
      ainCalReply(command_byte);
      DBG_PRINTF("[cmd] set-analog-cal ch=%u action=%u -> valid=%u db=%u mV\n",
                 (unsigned)ch, (unsigned)action, (unsigned)c.valid, (unsigned)c.deadband_mv);
      break;
    }

    case GET_I2C_SCAN_CMD: {
      // [01 B0] → [count, addr...]: every 7-bit address on the Qwiic bus
      // that ACKs a zero-length write. Bench check that the jack, cable and
      // sensor power are good before any register traffic. The scan runs in
      // QwiicBus (interrupt-driven); the reply is sent from serviceI2c() when
      // it finishes (~12 ms at 100 kHz on an empty bus). A bus error, or
      // running past qwiic_i2c_scan_budget_ms, gives status 4.
      if (!qwiic_present) {
        current_source_->sendResponse(command_byte, 1, "No Qwiic jack on this hardware variant");
        break;
      }
      if (QwiicBus::busy()
          || !QwiicBus::startScan(qwiic_i2c_addr_min, qwiic_i2c_addr_max, qwiic_i2c_scan_budget_ms)) {
        current_source_->sendResponse(command_byte, 4, "I2C bus busy");
        break;
      }
      deferI2cReply(command_byte, t_rx_us, buf + 2, (claimed_len >= 1) ? (uint8_t)(claimed_len - 1) : 0);
      cmd_deferred = true;
      break;
    }

    case SET_ANALOG_IN_CONFIG_CMD: {
      // [04 90 active_mask log_hz_lo log_hz_hi] — see src/AinSampler.h. The
      // host sets this from its rig configuration after connecting; it is not
      // stored. Refused during a closed-loop trial, whose input it would restart.
      if (claimed_len != 4) {
        current_source_->sendResponse(command_byte, 1, "Expected [04 90 active_mask log_hz_lo log_hz_hi]");
        break;
      }
      if (state_ == ArenaState::CLOSED_LOOP) {
        current_source_->sendResponse(command_byte, 1, "stop the closed-loop trial first");
        break;
      }
      const uint8_t mask = buf[pos];
      const uint16_t hz = (uint16_t)(buf[pos + 1] | ((uint16_t)buf[pos + 2] << 8));
      if (const char *err = AinSampler::configure(mask, hz)) {
        current_source_->sendResponse(command_byte, 1, err);
        break;
      }
      DBG_PRINTF("[cmd] set-analog-in-config mask=0x%02x log=%u Hz\n", (unsigned)mask, (unsigned)hz);
      ainConfigReply(command_byte);
      break;
    }


    case GET_ANALOG_IN_CONFIG_CMD: {
      ainConfigReply(command_byte);
      break;
    }

    case I2C_TRANSFER_CMD: {
      // [len B1 addr wlen w[0..wlen) rlen] → the rlen bytes read. The wlen
      // bytes are written first; a following read (rlen > 0) runs under a
      // repeated start with no STOP in between, which is what register-
      // pointer reads on every Qwiic sensor expect. wlen = 0 is a plain read,
      // rlen = 0 a plain write, both zero an ACK probe of the address.
      // Status: 1 bad framing, 2 NACK (address or data), 4 bus error /
      // timeout / bus busy, 5 short read. The transaction runs in QwiicBus
      // (interrupt-driven) and the reply is sent from serviceI2c() when it
      // finishes, so loop() is not held for the wire time.
      if (!qwiic_present) {
        current_source_->sendResponse(command_byte, 1, "No Qwiic jack on this hardware variant");
        break;
      }
      if (claimed_len < 4) {
        current_source_->sendResponse(command_byte, 1, "Expected [len B1 addr wlen w... rlen]");
        break;
      }
      uint8_t addr = buf[pos++];
      uint8_t wlen = buf[pos++];
      if (claimed_len != 4 + wlen) {
        current_source_->sendResponse(command_byte, 1, "wlen does not match frame length");
        break;
      }
      const uint8_t *wdata = buf + pos;
      uint8_t rlen = buf[pos + wlen];
      if (addr > 0x7F) {
        current_source_->sendResponse(command_byte, 1, "addr must be a 7-bit address");
        break;
      }
      if (rlen > qwiic_i2c_read_byte_count_max) {
        current_source_->sendResponse(command_byte, 1, "rlen exceeds 64");
        break;
      }
      if (QwiicBus::busy() || !QwiicBus::startTransfer(addr, wdata, wlen, rlen)) {
        current_source_->sendResponse(command_byte, 4, "I2C bus busy");
        break;
      }
      deferI2cReply(command_byte, t_rx_us, buf + 2, (uint8_t)(claimed_len - 1));
      cmd_deferred = true;
      break;
    }

    case GET_AO_VOLTAGE_CMD: {
      // Read the MCP4725 (5 bytes, layout at readDac()). Reply, 6 bytes:
      //   [0..1] live DAC register as uint16 LE mV (the original 2-byte reply)
      //   [2]    boot status, ao_boot_* bits in constants.h (set once by
      //          initAnalogOut(); not changed by this command)
      //   [3..4] EEPROM power-on default as uint16 LE mV, read now
      //   [5]    power-down bits: live in bits 1:0, EEPROM in bits 5:4 (0 = normal)
      // If the DAC does not answer now, the error text still carries the boot
      // status, so "never answered" and "worked at boot, failed later" differ.
      uint8_t r[5];
      if (!readDac(r)) {
        char msg[40];
        snprintf(msg, sizeof(msg), "I2C read failed (boot status 0x%02X)",
                 (unsigned)ao_boot_status_);
        current_source_->sendResponse(command_byte, 1, msg);
        break;
      }
      uint8_t status = r[0];
      uint16_t dac_code = ((uint16_t)r[1] << 4) | (r[2] >> 4);
      uint16_t mv = (uint16_t)((uint32_t)dac_code * 5000 / 4095);
      uint8_t pd = (status >> 1) & 0x03;  // PD1:PD0 are bits 2:1
      uint16_t ee_code = ((uint16_t)(r[3] & 0x0F) << 8) | r[4];
      uint16_t ee_mv = (uint16_t)((uint32_t)ee_code * 5000 / 4095);
      uint8_t ee_pd = (r[3] >> 5) & 0x03;
      ao_mv_ = mv;
      uint8_t payload[6] = { (uint8_t)(mv), (uint8_t)(mv >> 8), ao_boot_status_,
                             (uint8_t)(ee_mv), (uint8_t)(ee_mv >> 8),
                             (uint8_t)(pd | (ee_pd << 4)) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] get-ao-voltage hw_dac=%u hw_mv=%u status=0x%02X pd=%u%s\n",
                 (unsigned)dac_code, (unsigned)mv, (unsigned)status, (unsigned)pd,
                 pd ? " POWER-DOWN!" : "");
      break;
    }

    case SET_AO_LUT_CMD: {
      dropFrameCache();  // a new LUT must be applied by the next loadFrame (SD fast path B)
      // [len, 0xA2, mode, step_hz_lo, step_hz_hi, count_lo, count_hi, mv[0..n-1]×2]
      //   mode     uint8:  0 = frame-locked, 1 = time-based
      //   step_hz  uint16 LE: step rate for mode 1 (ignored for mode 0; max 1000 Hz)
      //   count    uint16 LE: LUT entry count
      //   mv[i]    uint16 LE each: 0–5000 mV
      // claimed_len = 1(cmd) + 1(mode) + 2(step_hz) + 2(count) + 2*count = 6 + 2*count
      if (claimed_len < 6) {
        current_source_->sendResponse(command_byte, 1, "Too short (need mode+step_hz+count)");
        break;
      }
      if (ao_mode_ != 0) {
        current_source_->sendResponse(
            command_byte, 1, "AO is in frame_number mode - SET_AO_MODE (0xA3) 0 first");
        break;
      }
      uint8_t  lut_mode = buf[pos++];
      uint16_t step_hz;
      memcpy(&step_hz, buf + pos, sizeof(step_hz)); pos += 2;
      uint16_t count;
      memcpy(&count,   buf + pos, sizeof(count));   pos += 2;

      if (lut_mode > 1) {
        current_source_->sendResponse(command_byte, 1, "mode must be 0 (frame-locked) or 1 (time-based)");
        break;
      }
      if (count == 0 || count > kAoLutMaxLen) {
        current_source_->sendResponse(command_byte, 1, "count out of range (1-4096)");
        break;
      }
      // Verify the framing length matches the declared count.
      uint32_t needed = 6u + (uint32_t)count * 2;
      if (needed > 255u || (uint8_t)needed != claimed_len) {
        current_source_->sendResponse(command_byte, 1, "count/length mismatch");
        break;
      }
      bool mv_error = false;
      for (uint16_t i = 0; i < count; ++i) {
        uint16_t mv;
        memcpy(&mv, buf + pos, sizeof(mv)); pos += 2;
        if (mv > 5000) {
          current_source_->sendResponse(command_byte, 1, "mv out of range (0-5000)");
          mv_error = true;
          break;
        }
        ao_lut_[i] = mv;
      }
      if (mv_error) break;

      ao_lut_len_     = count;
      ao_lut_mode_    = lut_mode;
      ao_lut_step_hz_ = step_hz;
      ao_lut_idx_     = 0;
      ao_lut_last_us_ = micros();
      if (!applyAoLut(0)) {
        ao_lut_len_ = 0;  // undo — DAC not responding
        current_source_->sendResponse(command_byte, 1, "I2C error writing LUT[0]");
        break;
      }

      uint8_t payload[2] = { (uint8_t)count, (uint8_t)(count >> 8) };
      current_source_->sendResponse(command_byte, 0, payload, sizeof(payload));
      DBG_PRINTF("[cmd] set-ao-lut mode=%u step=%u count=%u lut[0]=%u mV\n",
                 (unsigned)lut_mode, (unsigned)step_hz,
                 (unsigned)count, (unsigned)ao_lut_[0]);
      break;
    }

    // G6-dropped command. Echo with an explanatory message so a legacy G4 host
    // gets a clear signal rather than silent failure.
    case SWITCH_GRAYSCALE_CMD:
      current_source_->sendResponse(command_byte, 1,
                        "SWITCH_GRAYSCALE dropped for G6; mode inferred from stream size");
      break;

    default:
      showError(CE_UNKNOWN_CMD);
      current_source_->sendResponse(command_byte, 1, "Unknown command");
      break;
  }
  Health::clear();
  if (long_op && !Health::watchdogResume()) Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, command_byte);

  // Telemetry CMD record (Telemetry.h): receipt time, opcode, the reply's
  // status byte, and the first <= 8 request bytes after [len, cmd]. The
  // drain opcode itself is skipped — a 10 Hz poller looping on `more` would
  // otherwise fill the ring with records of reading the ring. 0xCA/0xCB/0xC2
  // and 0xA8 ARE recorded (they mark host connects / probes in the timeline).
  // Of a 0x8C block read only the requests that open the file, and errors, are recorded.
  if (command_byte != GET_TELEMETRY_BLOCK_CMD && !cmd_deferred && !cmd_unrecorded) {
    uint8_t plen = (claimed_len >= 1) ? (uint8_t)(claimed_len - 1) : 0;
    Telemetry::cmd(t_rx_us, command_byte, current_source_->lastResponseStatus(), buf + 2, plen);
  }
}

void CommandProcessor::handleStreamCommand(const ParsedCommand &cmd) {
#ifdef DEBUG_SERIAL
  uint32_t t0 = micros();
#endif
  endBlockRead();   // a streamed frame starts a display: no 0x8C file stays open under it
  const uint8_t *buf = cmd.data;
  uint32_t frame_byte_count = cmd.data_len - stream_header_byte_count;

  uint16_t block_size;
  // A streamed frame carries the ACTIVE rows only (ArenaRows.h).
  const uint32_t len_gs2  = stream_frame_prefix_byte_count + (uint32_t)ArenaRows::panels() * panel_block_byte_count_gs2;
  const uint32_t len_gs16 = stream_frame_prefix_byte_count + (uint32_t)ArenaRows::panels() * panel_block_byte_count_gs16;
  if (frame_byte_count == len_gs2) {
    block_size = G6::block_byte_count_gs2;
  } else if (frame_byte_count == len_gs16) {
    block_size = G6::block_byte_count_gs16;
  } else {
    DBG_PRINTF("[stream] bad frame size %lu (expected gs2=%u gs16=%u)\n",
               (unsigned long)frame_byte_count,
               (unsigned)len_gs2, (unsigned)len_gs16);
    enterAllOff();
    current_source_->sendResponse(STREAM_FRAME_CMD, 1, "Bad stream-frame size");
    return;
  }

  // A range byte above the largest range is never sent: refuse the frame and
  // leave the display as it is (a host that still sends a duty sees status 1
  // on every frame, instead of panels that go dark without a reason).
  if (G6::first_block_with_bad_range(buf + stream_header_byte_count + stream_frame_prefix_byte_count,
                                     ArenaRows::panels(), block_size) >= 0) {
    current_source_->sendResponse(STREAM_FRAME_CMD, 1, kRangeRefusedText);
    return;
  }

  // Copy the frame payload into our owned buffer so the network layer can
  // recycle its receive slot.
  invalidateFrameBuf();  // streamed frame replaces the SD frame
  memcpy(frame_buf_, buf + stream_header_byte_count, frame_byte_count);
  frame_byte_count_  = (uint16_t)frame_byte_count;
  block_byte_count_  = block_size;
  patchDispMode();

  // First-time entry into streaming, or grayscale-mode change → re-arm timer.
  bool need_rearm = (state_ != ArenaState::STREAMING_FRAME);

  if (!refresh_rate_explicit_) {
    uint32_t want = defaultRefreshFor(block_size);
    if (want != refresh_rate_hz_) {
      refresh_rate_hz_ = want;
      need_rearm = true;
    }
  }

  if (need_rearm && !enterStreamingFrame(block_size)) {
    // The display did not start (dark, ALL_OFF): not acknowledged.
    current_source_->sendResponse(STREAM_FRAME_CMD, 1, "refresh timer unavailable");
    return;
  }

  current_source_->sendResponse(STREAM_FRAME_CMD, 0, "");
  DBG_PRINTF("[stream] bytes=%lu block=%u refresh=%lu Hz dt=%lu us\n",
             (unsigned long)frame_byte_count, (unsigned)block_size,
             (unsigned long)refresh_rate_hz_, (unsigned long)(micros() - t0));
}

// ---------------------------------------------------------------------------
// get-controller-info (0xC2)
// ---------------------------------------------------------------------------

void CommandProcessor::handleGetControllerInfo() {
  // Response payload {version_byte, capability_bitmap, mac[6]} (g6_03 § 5).
  // The trailing 6 raw MAC bytes are the controller's physical-setup identity
  // (Teensy 4.1 burned-in unique ID, via QNEthernet — valid even when the
  // Ethernet link is down). Tolerant, additive extension: hosts that predate
  // it read only the first two bytes; webDisplayTools' decodeControllerInfo
  // reports mac:null when the payload is 2 bytes, so version stays 1.
  // The feature bitmap after the MAC is the same kind of extension:
  // [N, features[N]], present iff the payload is >= 9 + N bytes.
  uint8_t payload[9 + controller_feature_byte_count] = {
      controller_info_version,
      controller_capability_bitmap,
  };
  net_.macBytes(payload + 2);
  payload[8] = controller_feature_byte_count;
  for (uint8_t i = 0; i < controller_feature_byte_count; ++i) {
    payload[9 + i] = (uint8_t)(controller_feature_bitmap >> (8 * i));
  }
  current_source_->sendResponse(GET_CONTROLLER_INFO_CMD, 0, payload, sizeof(payload));
  DBG_PRINTF("[cmd] controller-info v=%u cap=0x%02X mac=%02X:%02X:%02X:%02X:%02X:%02X feat=0x%08lX\n",
             (unsigned)payload[0], (unsigned)payload[1], payload[2], payload[3],
             payload[4], payload[5], payload[6], payload[7],
             (unsigned long)controller_feature_bitmap);
}

// ---------------------------------------------------------------------------
// get-health (0xCA) — issue #50 soak-harness telemetry. Read-only, O(1), no
// SD I/O (the SD error code is SdFat's cached last-error, not a card query).
// Nothing here is clear-on-read: counters are cumulative since boot and a
// poller diffs successive samples. Layout (all little-endian), 66 bytes:
//
//   off  0  u8  ver              = 1 (schema version of this payload)
//   off  1  u8  flags            bit0 sd_mounted, bit1 pattern_open,
//                                bit2 display_active (state != ALL_OFF — same
//                                predicate as the CE_DISPLAY_ACTIVE guards),
//                                bit3 breadcrumb_valid (prev_* fields usable)
//   off  2  u32 uptime_ms        millis()
//   off  6  u32 loop_count       loop() iterations since boot
//   off 10  u32 loop_max_us      max loop() iteration since boot
//   off 14  u32 loop_max_1s_us   max loop() iteration in the last COMPLETED 1 s window
//   off 18  u32 sd_reads         readFrame() calls since boot
//   off 22  u32 sd_read_max_us   max readFrame() duration since boot
//   off 26  u8  sd_err           SdFat card errorCode() (0 = none)
//   off 27  u32 sd_err_data      SdFat card errorData()
//   off 31  u32 frames_sent      == GET_FRAMES_SENT (0x33)
//   off 35  u32 isr_count        refresh-timer ISRs since boot
//   off 39  u32 cmd70_count      SET_FRAME_POSITION commands RECEIVED (incl. rejected)
//   off 43  u8  state            ArenaState (0 ALL_OFF .. 7 ERROR_DISPLAY)
//   off 44  u16 cur_frame        cur_frame_index_
//   off 46  u32 reset_cause      SRC_SRSR captured at boot (then cleared)
//   off 50  u8  prev_breadcrumb     previous boot's last_op (Health::LastOp; 0 = idle/none)
//   off 51  u32 prev_breadcrumb_us  micros() stamp of that op in the previous boot
//   off 55  u8  prev_breadcrumb_arg opcode when prev_breadcrumb == OP_CMD, else 0
//   off 56  u8  prev_slow_op        previous boot's slowest single op
//   off 57  u32 prev_slow_us        ...and its duration
//   off 61  u8  slow_op             THIS boot's slowest single op so far
//   off 62  u32 slow_us             ...and its duration
//   ---- ver 2 tail (watchdog + ISR breadcrumb; Health.h) ----
//   off 66  u8  prev_isr_last       ISR the previous boot was inside when it died (0 none, 1 refresh, 2 dma, 3 wdog)
//   off 67  u32 prev_isr_count      ISR entries in the previous boot
//   off 71  u32 prev_wdog_pc        stacked PC captured by the watchdog pre-reset IRQ (valid when wdog_flags bit2)
//   off 75  u32 prev_wdog_lr        stacked LR at that moment
//   off 79  u8  wdog_flags          bit0 armed, bit1 prev reset = watchdog (SRSR wdog3), bit2 prev pc captured,
//                                   bit3 compiled in, bit4 long-op window (30 s) active, bit5 starving (test),
//                                   bit6 last RTWDOG reprogramming failed (state unknown)
//   off 80  u8  isr_last            THIS boot: ISR currently inside (live)
//   off 81  u32 isr_count           THIS boot: ISR entries
//   off 85  u32 wdog_kicks          THIS boot: watchdog refreshes
//   ---- ver 3 tail (RTWDOG raw state for the bench) ----
//   off 89  u32 wdog_cs_boot        WDOG3_CS as found before the first programming (reset default; expect 0x2520)
//   off 93  u32 wdog_cs_now         WDOG3_CS live readback (EN bit7, CMD32EN bit13, RCS bit10, ULK bit11, FLG bit14)
//   ---- ver 4 tail (measured timing) ----
//   off 97  u32 wdog_tick_hz        measured WDOG3_CNT tick rate (~127 on this silicon; == comparator rate per the two-point bench fit)
//   off 101 u32 wdog_toval_now      WDOG3_TOVAL live readback = tick_hz * s + 190 offset ticks (444 = 2.0 s normally, 4000 = 30 s long-op)
//   off 105 u8  wdog_verify         bit0 RCS timeout, bit1 EN mismatch, bit2 TOVAL mismatch, bit3 tick-rate fallback, bit4 key-width retry
//   ---- ver 5 tail (kick-path CNT diagnostics for the ~190-tick anomaly) ----
//   off 106 u16 wdog_cnt_before_max WDOG3_CNT read just BEFORE a refresh, max since boot (= longest kick gap in ticks)
//   off 108 u16 wdog_cnt_after_min  WDOG3_CNT read just AFTER a refresh, min since boot (0..1 if the refresh zeroes it)
//   off 110 u16 wdog_cnt_after_max  ... max since boot (anything large = refreshes not zeroing / being ignored)
//   off 112 u16 wdog_cnt_now        WDOG3_CNT live
//
// Bytes 0..54 are the layout agreed in issue #50; 55..65 are an additive
// tail (a SYSTEM_RESET sent by the host is itself a dispatched command, so
// prev_breadcrumb after a commanded reset always reads OP_CMD/0x01 — the
// slow-op fields are what carry the "what was wedging" answer).
// ---------------------------------------------------------------------------

namespace {

inline uint8_t *put8(uint8_t *p, uint8_t v)   { *p++ = v; return p; }
inline uint8_t *put16(uint8_t *p, uint16_t v) { *p++ = (uint8_t)v; *p++ = (uint8_t)(v >> 8); return p; }
inline uint8_t *put32(uint8_t *p, uint32_t v) {
  *p++ = (uint8_t)v; *p++ = (uint8_t)(v >> 8);
  *p++ = (uint8_t)(v >> 16); *p++ = (uint8_t)(v >> 24);
  return p;
}

}  // namespace

// ---------------------------------------------------------------------------
// get-panel-reply-stats (0xD4) — counters of the panel reply check
// (src/PanelReply.h: what is compared, and the classes). Read-only, O(1), not
// clear-on-read: a poller diffs successive samples (the counters are 32-bit
// and wrap); SET_PANEL_REPLY_CHECK (0xD5) bit1 clears. While the display runs,
// the totals, the last bad reply and the per-panel list of one reply are three
// snapshots taken one after the other, each consistent in itself. All
// little-endian.
//
// Summary, request [01 D4], and the reply of 0xD5: 69 + 2 * panels_max bytes
//   off  0  u8  ver            = 1
//   off  1  u8  flags          bit0 the check is on
//   off  2  u8  panels         panels the controller addresses (active rows x cols)
//   off  3  u8  panels_max     panels of this build (length of the per-panel list)
//   off  4  u32 checked        replies judged = the sum of the eight counters that follow
//   off  8  u32 match
//   off 12  u32 empty          reply 81 00 00: the panel rejected the previous block, restarted, or was still handling it
//   off 16  u32 none           all 00 or all FF: nothing drove the return line
//   off 20  u32 mismatch       the panel confirmed something else than was sent
//   off 24  u32 psram_empty    the same three classes when the previous block was a 4- or 5-byte
//   off 28  u32 psram_none     PSRAM index block (kept apart, not error counts yet)
//   off 32  u32 psram_mismatch
//   off 36  u32 absent         "none" from a panel the inventory's presence scan found absent (not an error)
//   off 40  u32 unchecked      replies not judged (previous transaction unknown)
//   off 44  u32 shift[3]       matches by return-path bit shift 0, 1, 2
//   off 56  u8  last_bad_panel 0-based panel of the last empty/none/mismatch reply; 0xFF = none
//   off 57  u8  last_bad_class 1 empty, 2 none, 3 mismatch; 0xFF = none
//   off 58  u8  last_bad_raw[4]  its first 4 bytes as received (not realigned)
//   off 62  u8  last_bad_exp[3]  the 3 bytes that were expected
//   off 65  u32 last_bad_ms    millis() of that reply
//   off 69  u16 bad[panels_max]  empty + none + mismatch per panel, row-major panel order, saturating
//
// One panel, request [02 D4 panel] (panel 1-based): 43 bytes
//   off  0  u8  ver            = 1
//   off  1  u8  panel          as requested
//   off  2  u8  flags          bit0 the controller addresses this panel, bit1 its expected reply is known,
//                              bit2 the inventory found it absent
//   off  3  u8  last_class     class of its last reply that was not a match (1 empty, 2 none, 3 mismatch;
//                              5, 6, 7 = the same after a PSRAM block); 0xFF = none
//   off  4  u32 match, off 8 empty, off 12 none, off 16 mismatch,
//           off 20 psram_empty, off 24 psram_none, off 28 psram_mismatch, off 32 absent
//   off 36  u8  last_raw[4]    first 4 bytes of that reply as received
//   off 40  u8  last_exp[3]    the 3 bytes that were expected
// ---------------------------------------------------------------------------

void CommandProcessor::handleGetPanelReplyStats(uint8_t command_byte, bool one_panel, uint8_t panel_number) {
  constexpr uint8_t kVer = 1;
  constexpr size_t  kSummaryLen = 69 + 2 * (size_t)PanelReply::kPanels;
  static_assert(kSummaryLen <= byte_count_per_response_max - 3, "panel reply summary must fit one framed reply");
  uint8_t payload[kSummaryLen];
  uint8_t *p = payload;
  p = put8(p, kVer);
  if (one_panel) {
    const uint8_t idx = (uint8_t)(panel_number - 1);
    const PanelReply::PanelStats ps = PanelReply::panel(idx);
    uint8_t flags = 0;
    if (idx < ArenaRows::panels()) flags |= 0x01;
    if (PanelReply::known(idx))    flags |= 0x02;
    if (PanelReply::absent(idx))   flags |= 0x04;
    p = put8 (p, panel_number);
    p = put8 (p, flags);
    p = put8 (p, ps.last_class);
    p = put32(p, ps.match);
    p = put32(p, ps.empty);
    p = put32(p, ps.none);
    p = put32(p, ps.mismatch);
    p = put32(p, ps.psram_empty);
    p = put32(p, ps.psram_none);
    p = put32(p, ps.psram_mismatch);
    p = put32(p, ps.absent);
    for (uint8_t i = 0; i < PanelReply::kRawBytes; ++i)   p = put8(p, ps.last_raw[i]);
    for (uint8_t i = 0; i < PanelReply::kReplyBytes; ++i) p = put8(p, ps.last_exp[i]);
  } else {
    const PanelReply::Totals  t  = PanelReply::totals();
    const PanelReply::LastBad lb = PanelReply::lastBad();
    uint16_t bad[PanelReply::kPanels];
    PanelReply::badPerPanel(bad);
    p = put8 (p, PanelReply::enabled() ? 0x01 : 0x00);
    p = put8 (p, ArenaRows::panels());
    p = put8 (p, PanelReply::kPanels);
    p = put32(p, t.checked);
    p = put32(p, t.match);
    p = put32(p, t.empty);
    p = put32(p, t.none);
    p = put32(p, t.mismatch);
    p = put32(p, t.psram_empty);
    p = put32(p, t.psram_none);
    p = put32(p, t.psram_mismatch);
    p = put32(p, t.absent);
    p = put32(p, t.unchecked);
    for (uint8_t i = 0; i < 3; ++i) p = put32(p, t.shift[i]);
    p = put8 (p, lb.panel);
    p = put8 (p, lb.cls);
    for (uint8_t i = 0; i < PanelReply::kRawBytes; ++i)   p = put8(p, lb.raw[i]);
    for (uint8_t i = 0; i < PanelReply::kReplyBytes; ++i) p = put8(p, lb.exp[i]);
    p = put32(p, lb.ms);
    for (uint8_t i = 0; i < PanelReply::kPanels; ++i) p = put16(p, bad[i]);
  }
  current_source_->sendResponse(command_byte, 0, payload, (size_t)(p - payload));
}

// GET_PANEL_TAIL (0xD8): what each panel last reported in its reply tail
// (PanelReply.h "REPLY TAIL"). Little-endian. Ages are counted by the
// controller from the moment the value arrived, on a 32-bit millisecond clock:
// a value kept for more than 49.7 days reports its age modulo that.
//
// [01 D8], every panel (4 + 4 * panels of this build bytes; the number of
// records is (length - 4) / 4):
//   off 0  u8  version (1)
//   off 1  u8  flags: bit0 reply check on (off = no tails are received),
//                     bit1 telemetry events on (off = nothing is logged)
//   off 2  u8  temperature log period, 100 ms units (0 = on change only)
//   off 3  u8  panels addressed now (active rows); the records cover every
//              panel of this build
//   then per panel, 4 bytes:
//     u16 temperature, 0.1 C (0 = 0 C or below, 1022 = 102.2 C or above);
//         0xFFFF = this panel has never sent one
//     u8  status flags (bit0 restarted, bit1 error showing, bit2 error event,
//         bit3 queue drop, bit4 scan fault, bit5 PSRAM missing);
//         0xFF = this panel has never sent a status
//     u8  age of the temperature, 100 ms units, 254 = 25.4 s or more;
//         0xFF = no temperature
//
// [02 D8 panel], one panel (41 bytes):
//   off 0  u8  version (1)
//   off 1  u8  panel (1-based)
//   off 2  u8  flags: bit0 addressed (within the active rows),
//                     bit1 marked absent by the panel inventory
//   off 3  u16 temperature (as above)
//   off 5  u8  status flags (as above)
//   off 6  u8  latest error event: 0 = ERR, 1-99 = PE01-PE99, 100-127 = CE;
//              0xFF = none
//   off 7  u32 age of the temperature, ms; 0xFFFFFFFF = none
//   off 11 u32 age of the status, ms; 0xFFFFFFFF = none
//   off 15 u32 age of the error event, ms; 0xFFFFFFFF = none
//   off 19 u32 accepted   temperature, status and error messages taken
//   off 23 u32 rejected   wrong check, or a temperature jump not confirmed
//   off 27 u32 stale      temperature or status on the first reply after a pause
//   off 31 u32 unknown    right check, a type this build does not know
//   off 35 u16 error events received (saturates at 65535)
//   off 37 u32 replies of this panel that matched (the reply check's count):
//              a panel that matches and never reports has no tail firmware
// The counts are cleared with the reply-check counters (0xD5 bit1); the
// latest values stay.
void CommandProcessor::handleGetPanelTail(uint8_t command_byte, bool one_panel, uint8_t panel_number) {
  constexpr uint8_t kVer = 1;
  constexpr size_t  kAllLen = 4 + 4 * (size_t)PanelReply::kPanels;
  // sendResponse drops a payload unless 3 + length < byte_count_per_response_max.
  static_assert(3 + kAllLen < byte_count_per_response_max, "panel tail table must fit one framed reply");
  static_assert(kAllLen >= 41, "the buffer also holds the one-panel record");
  uint8_t payload[kAllLen];
  uint8_t *p = payload;
  // The clock is read AFTER each snapshot: a value that arrives (in the
  // transfer-complete interrupt) in between is in neither, so an age is never
  // a wrapped difference.
  p = put8(p, kVer);
  if (one_panel) {
    const uint8_t idx = (uint8_t)(panel_number - 1);
    const PanelReply::TailStats t = PanelReply::tail(idx);
    const uint32_t now = millis();
    uint8_t flags = 0;
    if (idx < ArenaRows::panels()) flags |= 0x01;
    if (PanelReply::absent(idx))   flags |= 0x02;
    p = put8 (p, panel_number);
    p = put8 (p, flags);
    p = put16(p, t.temp);
    p = put8 (p, t.status);
    p = put8 (p, t.last_error);
    p = put32(p, t.temp       == PanelReply::kTailTempNone   ? 0xFFFFFFFFu : (uint32_t)(now - t.temp_ms));
    p = put32(p, t.status     == PanelReply::kTailStatusNone ? 0xFFFFFFFFu : (uint32_t)(now - t.status_ms));
    p = put32(p, t.last_error == PanelReply::kTailErrorNone  ? 0xFFFFFFFFu : (uint32_t)(now - t.error_ms));
    p = put32(p, t.accepted);
    p = put32(p, t.rejected);
    p = put32(p, t.stale);
    p = put32(p, t.unknown);
    p = put16(p, t.error_events);
    p = put32(p, PanelReply::panel(idx).match);
  } else {
    p = put8(p, (uint8_t)((PanelReply::enabled() ? 0x01 : 0x00) | (Telemetry::enabled() ? 0x02 : 0x00)));
    p = put8(p, PanelReply::tailTempPeriod());
    p = put8(p, ArenaRows::panels());
    for (uint8_t i = 0; i < PanelReply::kPanels; ++i) {
      const PanelReply::TailStats t = PanelReply::tail(i);
      uint8_t age = 0xFF;
      if (t.temp != PanelReply::kTailTempNone) {
        const uint32_t tenths = (uint32_t)(millis() - t.temp_ms) / 100u;
        age = (uint8_t)(tenths > 254u ? 254u : tenths);
      }
      p = put16(p, t.temp);
      p = put8 (p, t.status);
      p = put8 (p, age);
    }
  }
  current_source_->sendResponse(command_byte, 0, payload, (size_t)(p - payload));
}

// GET_DIO34_PWM (0x93) reply, also the reply of SET_DIO34_PWM (0x92). 16 bytes,
// little-endian: ver u8 (1), flags u8 (bit0 this build drives the ports,
// bit1 the pair is in output mode, bit2 the timer runs, bit3 a duty was
// dropped by the host timeout and none was set since), duty3 u16, duty4 u16
// (thousandths), period_us u32, periods u32 (periods started since boot),
// timeout_s u8 (0 = off), timeouts u8 (drops since boot, saturating).
void CommandProcessor::sendDio34Pwm(uint8_t command_byte) {
  const DioPair::PwmState s = DioPair::pwm();
  uint8_t payload[16];
  uint8_t *p = payload;
  p = put8(p, 1);
  p = put8(p, (uint8_t)((s.timed_out ? 0x08 : 0) | (DioPair::present() ? 0x01 : 0) |
                        (DioPair::mode() == DioPair::kModeOutputs ? 0x02 : 0) |
                        (s.running ? 0x04 : 0)));
  p = put16(p, s.duty[0]);
  p = put16(p, s.duty[1]);
  p = put32(p, s.period_us);
  p = put32(p, s.periods);
  p = put8(p, s.timeout_s);
  p = put8(p, s.timeouts);
  current_source_->sendResponse(command_byte, 0, payload, (size_t)(p - payload));
}

FLASHMEM void CommandProcessor::handleGetHealth() {
  constexpr uint8_t kHealthVersion    = 6;   // v2 +23 B watchdog/ISR; v3 +8 B raw CS; v4 +9 B timing; v5 +8 B kick CNT; v6 +26 B CPU load (offsets never move)
  static_assert(Health::LOAD_SECTION_COUNT == 5, "GET_HEALTH v6 carries exactly 5 load sections; a different count needs a new version");
  constexpr size_t  kHealthPayloadLen = 114 + 6 + 2 * Health::LOAD_SECTION_COUNT + 4 + 6;  // 140
  const Health::Stats &hs = Health::stats;

  uint8_t flags = 0;
  if (sd_.available())                flags |= 0x01;
  if (sd_.patternOpen())              flags |= 0x02;
  if (state_ != ArenaState::ALL_OFF)  flags |= 0x04;
  if (hs.prev_valid)                  flags |= 0x08;

  uint8_t payload[kHealthPayloadLen];
  uint8_t *p = payload;
  p = put8 (p, kHealthVersion);
  p = put8 (p, flags);
  p = put32(p, millis());
  p = put32(p, hs.loop_count);
  p = put32(p, hs.loop_max_us);
  p = put32(p, hs.loop_max_1s_us);
  p = put32(p, hs.sd_reads);
  p = put32(p, hs.sd_read_max_us);
  p = put8 (p, sd_.cardErrorCode());
  p = put32(p, sd_.cardErrorData());
  p = put32(p, spi_.framesSent());
  p = put32(p, spi_.isr_count_);
  p = put32(p, hs.cmd70_count);
  p = put8 (p, (uint8_t)state_);
  p = put16(p, cur_frame_index_);
  p = put32(p, hs.reset_cause);
  p = put8 (p, hs.prev_last_op);
  p = put32(p, hs.prev_stamp_us);
  p = put8 (p, hs.prev_op_arg);
  p = put8 (p, hs.prev_slow_op);
  p = put32(p, hs.prev_slow_us);
  p = put8 (p, Health::slowOp());
  p = put32(p, Health::slowUs());
  p = put8 (p, hs.prev_isr_last);
  p = put32(p, hs.prev_isr_count);
  p = put32(p, hs.prev_wdog_pc);
  p = put32(p, hs.prev_wdog_lr);
  p = put8 (p, Health::watchdogFlags());
  p = put8 (p, Health::isrLast());
  p = put32(p, Health::isrCount());
  p = put32(p, hs.wdog_kicks);
  p = put32(p, Health::watchdogCsAtBoot());
  p = put32(p, Health::watchdogCsNow());
  p = put32(p, Health::watchdogTickHz());
  p = put32(p, Health::watchdogTovalNow());
  p = put8 (p, Health::watchdogVerify());
  p = put16(p, Health::watchdogCntBeforeMax());
  p = put16(p, Health::watchdogCntAfterMin());
  p = put16(p, Health::watchdogCntAfterMax());
  p = put16(p, Health::watchdogCntNow());
  // v6: CPU load, last completed ~1 s window (Health.h "CPU load").
  const Health::Load &ld = Health::load;
  p = put16(p, ld.busy_permille);
  p = put16(p, ld.busy_permille_max);
  p = put16(p, ld.isr_permille);
  for (uint8_t s = 0; s < Health::LOAD_SECTION_COUNT; ++s) p = put16(p, ld.section_permille[s]);
  p = put32(p, ld.loops_per_s);
  p = put16(p, ld.window_ms);
  p = put16(p, ld.windows);
  p = put16(p, ld.windows_dropped);
  static_assert(kHealthPayloadLen <= byte_count_per_response_max - 3,
                "GET_HEALTH payload must fit one framed reply");
  current_source_->sendResponse(GET_HEALTH_CMD, 0, payload, (size_t)(p - payload));
}

// ---------------------------------------------------------------------------
// get-crashreport (0xCC) — raw passthrough of the top 128 B of OCRAM: PJRC's
// arm_fault_info_struct at 0x2027FF80 {len, ipsr, cfsr, hfsr, mmfar, bfar, ret,
// xpsr, temp(float), time, crc} (44 B; len == 0 means no fault recorded:
// Health::begin() zeroes a record whose len is neither 0 nor 11), then
// PJRC's own breadcrumb words at 0x2027FFC0. Readable without DEBUG_SERIAL and
// NEVER cleared by this read (CrashReport.clear() is only called by the core's
// printTo — which the DEBUG_SERIAL boot banner invokes, so DEBUG builds hand
// over a cleared record; the performance build preserves it until the next
// fault overwrites it).
// ---------------------------------------------------------------------------

void CommandProcessor::handleGetCrashReport() {
  uint8_t payload[Health::crashreport_len];
  memcpy(payload, reinterpret_cast<const void *>(Health::crashreport_addr), sizeof(payload));
  static_assert(Health::crashreport_len <= byte_count_per_response_max - 4,
                "GET_CRASHREPORT payload must fit one framed reply");
  current_source_->sendResponse(GET_CRASHREPORT_CMD, 0, payload, sizeof(payload));
}

// ---------------------------------------------------------------------------
// get-firmware-version (0xCB) — which build is this controller running?
// Read-only, O(1), no SD I/O: every value is a compile-time constant from
// src/Version.h, injected per build by scripts/build_version.py from the git
// checkout. Advertised by the same capability bit 7 as 0xCA (both shipped in
// the same build; older firmware flashes CE 01 on an unknown opcode, so hosts
// gate on the bit rather than probing). Layout, 46 bytes, ASCII fields
// right-padded with spaces (never NUL-terminated on the wire):
//
//   off  0  u8   ver         = 1 (schema version of this payload)
//   off  1  u8   rows        ACTIVE panel rows (ArenaRows.h; the build's row count is GET_ACTIVE_ROWS byte 1)
//   off  2  u8   cols        panel_count_per_frame_col
//   off  3  u8   flags       bit0 dirty working tree at build, bit1 DEBUG_SERIAL build,
//                            bit2 telemetry ring compiled in (0xA8/0xA9 present),
//                            bit3 GET_CRASHREPORT 0xCC + GET_HEALTH ver >= 2 present
//                            bit4 free-running refresh timer (SET_FRAME_POSITION never disarms/re-arms the PIT)
//   off  4  char sha[8]      short git SHA, lowercase hex; "unknown " without git
//   off 12  char date[10]    build date UTC "YYYY-MM-DD"
//   off 22  char branch[24]  git branch; "detached" for detached HEAD; "unknown"
//                            when unavailable; truncated to 24
// ---------------------------------------------------------------------------

namespace {

// Copy src into a fixed-width field: truncate to `len`, right-pad with spaces.
inline uint8_t *putField(uint8_t *p, const char *src, size_t len) {
  size_t i = 0;
  for (; i < len && src[i] != '\0'; ++i) *p++ = (uint8_t)src[i];
  for (; i < len; ++i) *p++ = ' ';
  return p;
}

}  // namespace

void CommandProcessor::handleGetFirmwareVersion() {
  using namespace AC::version;
  uint8_t flags = 0;
  if (fw_git_dirty)     flags |= fw_flag_dirty;
  if (fw_debug_build)   flags |= fw_flag_debug;
  if (fw_has_telemetry) flags |= fw_flag_telemetry;  // hosts gate SET_TELEMETRY on this, not on 0xC2 bit 7
  if (fw_has_crashreport) flags |= fw_flag_crashreport;  // hosts gate GET_CRASHREPORT 0xCC (+ HEALTH v2) on this
  if (fw_freerun_refresh) flags |= fw_flag_freerun_refresh;  // variant marker for run logs: 0x70 no longer touches the PIT
  if (fw_sd_fastpath)     flags |= fw_flag_sd_fastpath;      // O(1) seeks + same-index skip + FRAME 26 B + GET_SD_INFO 0xCD
  if (fw_has_dio34)       flags |= fw_flag_dio34;            // SET_DIO34 0xAE / GET_DIO34 0xAF + STATE kind 15
  if (fw_sd_diag)         flags |= fw_flag_sd_diag;          // SET_SD_DIAG 0xCE + STATE kind 14 present — hosts gate 0xCE on THIS bit

  uint8_t payload[fw_version_payload_len];
  uint8_t *p = payload;
  p = put8(p, fw_version_payload_version);
  p = put8(p, ArenaRows::rows());  // ACTIVE rows (ArenaRows.h); the build's maximum is GET_ACTIVE_ROWS byte 1
  p = put8(p, panel_count_per_frame_col);
  p = put8(p, flags);
  p = putField(p, fw_git_sha,    fw_sha_field_len);
  p = putField(p, fw_build_date, fw_date_field_len);
  p = putField(p, fw_git_branch, fw_branch_field_len);
  static_assert(fw_version_payload_len == 46, "GET_FIRMWARE_VERSION payload is 46 bytes");
  static_assert(fw_version_payload_len <= byte_count_per_response_max - 3,
                "GET_FIRMWARE_VERSION payload must fit one framed reply");
  current_source_->sendResponse(GET_FIRMWARE_VERSION_CMD, 0, payload, (size_t)(p - payload));
  DBG_PRINTF("[cmd] firmware-version %s%s (%s) built %s, %ux%u%s\n",
             fw_git_sha, fw_git_dirty ? "-dirty" : "", fw_git_branch, fw_build_date,
             (unsigned)ArenaRows::rows(), (unsigned)panel_count_per_frame_col,
             fw_debug_build ? " DEBUG_SERIAL" : "");
}

// ---------------------------------------------------------------------------
// get-sd-info (0xCD): SD card identity + volume geometry, 30-byte payload.
// Every card-comparison / stall measurement must be attributable to a specific
// card: SdFat caches CID and CSD at mount, so this is O(1) with no card traffic.
//   off  0  u8   ver = 1
//   off  1  u8   flags  bit0 mounted, bit1 cid valid, bit2 csd valid
//   off  2  u8   card_type  SdFat type(): 0 none, 1 SD1, 2 SD2, 3 SDHC/SDXC
//   off  3  u8   fat_type   12 / 16 / 32, 64 = exFAT, 0 unknown
//   off  4  u32  sectors    capacity in 512 B sectors (CSD)
//   off  8  u32  bytes_per_cluster
//   off 12  u8[16] cid      raw CID: MID @0, OID @1-2, PNM @3-7, PRV @8, PSN @9-12, MDT @13-14, CRC @15
//   off 28  u8   sd_status_maint  SD 6.0 §4.18 maintenance support bits (SD_STATUS b328/329); 0xFF = not read
//   off 29  u8   sd_diag    SET_SD_DIAG (0xCE): bit0 legacy seek requested, bit1 no same-index skip, bit2 legacy seek APPLIED to the currently open file
// Status 1 (payload still sent, flags bit0 clear) when no card is mounted.
// Gated on GET_FIRMWARE_VERSION flags bit 5 (fw_flag_sd_fastpath).
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// set-sd-diag (0xCE): [02 CE flags] — bench A/B switches for the causal test of
// the card stalls (2026-09-13). bit0 = legacy seek: the NEXT pattern open skips
// contiguousRange(), so FatFile::seekSet walks the FAT chain again (the
// pre-fast-path behaviour; on this 4 KB-cluster card the 813 KB pattern's chain
// spans two FAT sectors → a FAT-sector read from the card on most backward
// seeks — the suspected read-disturb hot spot). bit1 = no same-index skip: every
// 0x70 reads its frame (takes effect immediately). Both default OFF at boot and
// are reported in GET_SD_INFO byte 29 and in STATE(sd_layout) code bit 2 (legacy
// seek at that open), so every log line carries the arm it was recorded under.
// Reply: status 0, payload = the flags now in force.
// ---------------------------------------------------------------------------

void CommandProcessor::handleSetSdDiag(const ParsedCommand &cmd) {
  uint8_t claimed_len = cmd.data[0];
  if (claimed_len != 2) {
    current_source_->sendResponse(SET_SD_DIAG_CMD, 1, "Expected [02 CE flags]");
    return;
  }
  uint8_t flags = cmd.data[2];
  if (flags & ~0x03) {
    current_source_->sendResponse(SET_SD_DIAG_CMD, 1, "SET_SD_DIAG: bits 2-7 reserved");
    return;
  }
  if ((flags & 0x01) && sd_.fatType() == 64) {
    // exFAT: the library flags every file contiguous at open, so the legacy arm
    // would silently equal the fast path — refuse rather than mislabel a run.
    current_source_->sendResponse(SET_SD_DIAG_CMD, 1, "SET_SD_DIAG: legacy seek has no effect on exFAT");
    return;
  }
  sd_.setLegacySeek(flags & 0x01);
  sd_skip_same_index_ = !(flags & 0x02);
  if (!sd_skip_same_index_) sd_cache_ok_ = false;  // the next 0x70 reads even if it repeats the index
  uint8_t echo = sdDiagFlags();
  Telemetry::state(Telemetry::ST_TELEMETRY, 0xCE, echo);  // timeline marker: arm switch (code 0xCE, arg = flags)
  current_source_->sendResponse(SET_SD_DIAG_CMD, 0, &echo, 1);
  DBG_PRINTF("[cmd] set-sd-diag flags=0x%02X\n", (unsigned)echo);
}

uint8_t CommandProcessor::sdDiagFlags() const {
  return (uint8_t)((sd_.legacySeek() ? 0x01 : 0) | (sd_skip_same_index_ ? 0 : 0x02));
}

void CommandProcessor::handleGetSdInfo() {
  SdManager::CardInfo ci;
  const bool mounted = sd_.cardInfo(ci);
  uint8_t payload[30];
  uint8_t *p = payload;
  p = put8(p, 1);
  p = put8(p, (uint8_t)((mounted ? 1 : 0) | (ci.cid_valid ? 2 : 0) | (ci.csd_valid ? 4 : 0)));
  p = put8(p, ci.card_type);
  p = put8(p, ci.fat_type);
  p = put32(p, ci.sectors);
  p = put32(p, ci.bytes_per_cluster);
  memcpy(p, ci.cid, sizeof(ci.cid)); p += sizeof(ci.cid);
  p = put8(p, 0xFF);  // SD_STATUS maintenance bits: SdFat 2.1.2 exposes no ACMD13 reader
  p = put8(p, (uint8_t)(sdDiagFlags() | (sd_.appliedLegacySeek() ? 0x04 : 0)));  // byte 29: bits 0-1 requested, bit 2 legacy seek APPLIED to the open file
  static_assert(sizeof(payload) == 30, "GET_SD_INFO payload is 30 bytes");
  current_source_->sendResponse(GET_SD_INFO_CMD, mounted ? 0 : 1, payload, (size_t)(p - payload));
}

// ---------------------------------------------------------------------------
// Telemetry ring (issue #50 follow-on; layout + semantics in src/Telemetry.h,
// README § Telemetry ring). Both opcodes were reserved by fw PR #47 for this
// stream; hosts gate them on GET_FIRMWARE_VERSION (0xCB) flags bit 2
// (fw_flag_telemetry) — the 0xC2 capability byte is full.
//
// set-telemetry (0xA8): [04 A8 flags rate_lo rate_hi] or [02 A8 flags].
//   flags bit0 = record events (default ON at boot); bit7 = synthetic producer
//   (bench test T1: a dummy CMD record, cmd 0xFE, at `rate` records/s, paced
//   from loop(); off at boot); bit4 = watchdog bits present, then bit6 =
//   watchdog OFF, bit5 = starve (bench test) — see Health.h; bits 1..3 reserved.
//   The 2-byte form leaves `rate` unchanged. Reply: status 0, no payload.
// ---------------------------------------------------------------------------

void CommandProcessor::handleSetTelemetry(const ParsedCommand &cmd) {
  const uint8_t *buf = cmd.data;
  uint8_t claimed_len = buf[0];
  if (claimed_len != 2 && claimed_len != 4) {
    current_source_->sendResponse(SET_TELEMETRY_CMD, 1,
                                  "Expected [04 A8 flags rate_lo rate_hi] or [02 A8 flags]");
    return;
  }
  uint8_t flags = buf[2];
  int32_t rate  = -1;  // -1 = unchanged (2-byte form)
  if (claimed_len == 4) {
    uint16_t r;
    memcpy(&r, buf + 3, sizeof(r));
    rate = r;
  }
  Telemetry::configure(flags, rate);  // records STATE(telemetry, flags, rate) itself
  // Watchdog bench control (Health.h): applied ONLY when bit4 ("watchdog bits
  // present") is set, so a plain logging enable/disable (0x01 / 0x00) never
  // touches watchdog policy. bit6 = watchdog OFF, bit5 = starve it (stop
  // kicking -> reset in 2 s, validates the crash-dump path end to end).
  if (flags & 0x10) {
    if (!Health::watchdogSetEnabled(!(flags & 0x40))) {
      Telemetry::state(Telemetry::ST_TELEMETRY, 0xEE, SET_TELEMETRY_CMD);  // RTWDOG refused; state unknown
    }
    Health::watchdogStarve((flags & 0x20) != 0);
  }
  current_source_->sendResponse(SET_TELEMETRY_CMD, 0, "");
  DBG_PRINTF("[cmd] set-telemetry flags=0x%02X rate=%ld\n", (unsigned)flags, (long)rate);
}

// ---------------------------------------------------------------------------
// get-telemetry-block (0xA9): [08 A9 ack_seq(u32 LE) max_bytes(u16 LE) flags].
//   1. Free (advance read_off past) every record with seq <= ack_seq.
//      ack_seq = 0xFFFFFFFF means "no ack".
//   2. Reply with the 18-byte block header + as many WHOLE records from
//      read_off as fit in min(max_bytes, 178) bytes, WITHOUT advancing
//      read_off — they are freed only by a later ack, so a lost reply is
//      recovered by re-asking with the same ack_seq. `flags` is reserved.
//
// Reply payload (little-endian), 18-byte header then records verbatim:
//   off  0  u32 t_now_us    micros() at reply time (host clock pairing)
//   off  4  u32 first_seq   seq of the first returned record; 0 if none
//   off  8  u16 n_records   records in this block
//   off 10  u32 dropped     records dropped since the ring was initialised
//   off 14  u8  more        1 if unread records remain after this block
//   off 15  u8  flags       bit0 events_enabled, bit1 ring contents survived
//                           a reboot (boot_count > 0 since init), bit2 ring
//                           disabled: heap collision (Telemetry.h heap guard),
//                           bit3 synthetic producer on
//   off 16  u16 boot_count  boots that kept this ring (saturates at 65535)
//
// 178, not 180: SerialManager::sendResponse accepts a payload only while
// 3 + payload_len < RESP_BUF_SIZE (200), i.e. payload <= 196 B, and the
// header takes 18 of those.
// ---------------------------------------------------------------------------

void CommandProcessor::handleGetTelemetryBlock(const ParsedCommand &cmd) {
  const uint8_t *buf = cmd.data;
  uint8_t claimed_len = buf[0];
  if (claimed_len < 7) {  // flags byte optional; ack_seq + max_bytes required
    current_source_->sendResponse(GET_TELEMETRY_BLOCK_CMD, 1,
                                  "Expected [08 A9 ack_seq(4) max_bytes(2) flags]");
    return;
  }
  // A ring disabled by the heap guard still answers: header only, flags bit2
  // set, counters 0 (the ring memory is not touched again this boot).
  uint32_t ack_seq;
  uint16_t max_bytes;
  memcpy(&ack_seq,   buf + 2, sizeof(ack_seq));
  memcpy(&max_bytes, buf + 6, sizeof(max_bytes));

  constexpr size_t kBlockHeaderLen = 18;
  constexpr size_t kPayloadMax     = byte_count_per_response_max - 4;  // 196: 3 framing bytes + payload < 200
  constexpr size_t kRecordBytesMax = kPayloadMax - kBlockHeaderLen;    // 178
  static_assert(kRecordBytesMax == 178, "GET_TELEMETRY_BLOCK record budget is 178 B");
  static_assert(kRecordBytesMax >= Telemetry::kRecordLenMax,
                "a block must be able to carry at least one maximal record");

  Telemetry::ack(ack_seq);

  uint8_t payload[kPayloadMax];
  Telemetry::BlockInfo info;
  size_t budget = (max_bytes < kRecordBytesMax) ? max_bytes : kRecordBytesMax;
  size_t n = Telemetry::peek(payload + kBlockHeaderLen, budget, info);

  uint8_t  flags = Telemetry::blockFlags();
  uint32_t boots = Telemetry::bootCount();

  uint8_t *p = payload;
  p = put32(p, micros());
  p = put32(p, info.first_seq);
  p = put16(p, info.n_records);
  p = put32(p, Telemetry::dropped());
  p = put8 (p, info.more ? 1 : 0);
  p = put8 (p, flags);
  p = put16(p, boots > 0xFFFF ? 0xFFFF : (uint16_t)boots);
  current_source_->sendResponse(GET_TELEMETRY_BLOCK_CMD, 0, payload, kBlockHeaderLen + n);
}

// ---------------------------------------------------------------------------
// trial-params (0x08) — selects display mode 2/3/4 and the SD pattern.
//
// Payload layout (after the [len, 0x08] framing):
//   param[0]    mode        (2 = open loop, 3 = show frame, 4 = closed loop)
//   param[1:2]  pattern_id  uint16 LE (1-based index into /patterns/*.pat)
//   param[3:4]  frame_rate  int16 LE  (Hz; Mode 2: positive = forward, negative = reverse)
//   param[5:6]  init_pos    uint16 LE  (initial frame index, 0-based)
//   param[7:8]  gain        int16 LE  (Mode 4 velocity scaling, 10x fps/V)
//   param[9:10] duration    uint16 LE  (AC::constants::duration_tick_ms ticks;
//                                       0 = no controller-run auto-stop)
//   param[11]   range       uint8: 0 = the range byte stored in the pattern
//                           (default, and what messages that omit this byte
//                           already mean), 1-7 = display every frame of THIS
//                           trial at range 0-6 (issue #33; transmit-time
//                           only, SD untouched). 8-255 are refused.
//   param[12]   loop_input  uint8, Mode 4 only: which analog input drives the
//                           loop. 0 = Analog In 1 (default — and what
//                           messages that omit this byte mean), 1 = Analog
//                           In 1 minus Analog In 2. Other values are refused.
//                           Hosts gate on 0xC2 feature bit 4; older firmware
//                           ignores the byte.
//
// Frame length is 0x0C (11 params) for messages that don't declare a range
// override, 0x0D (12 params) to append one, or 0x0E (13 params) to also name
// the loop input; all are accepted.
// ---------------------------------------------------------------------------

void CommandProcessor::handleTrialParams(const ParsedCommand &cmd) {
  // PR #27 review point 8: trial-start opens a pattern via sd_.openPattern(),
  // an SD read, mid-transfer of an unrelated dl_/ul_/ar_ operation. Same
  // reasoning as the ALL_ON guard above: not corrupting (SD is SDIO, and
  // loop() is single-threaded so accesses are naturally serialized), but
  // confusing to have the display change while an SD transfer is still in
  // flight, so refuse it rather than let it interleave.
  if (dl_active_ || ul_active_ || ar_active_) {
    current_source_->sendResponse(TRIAL_PARAMS_CMD, 1, "SD transfer in progress");
    return;
  }

  const uint8_t *p = cmd.data + 2;          // first param byte
  uint8_t param_len = cmd.data[0] - 1;       // claimed_len minus the cmd byte
  if (param_len < 11) {
    showError(CE_BAD_PAYLOAD_LEN);
    current_source_->sendResponse(TRIAL_PARAMS_CMD, 1, "TRIAL_PARAMS too short");
    return;
  }

  uint8_t  mode       = p[0];
  uint16_t pattern_id = (uint16_t)p[1] | ((uint16_t)p[2] << 8);
  int16_t  frame_rate = (int16_t)((uint16_t)p[3] | ((uint16_t)p[4] << 8));
  uint16_t init_pos   = (uint16_t)p[5] | ((uint16_t)p[6] << 8);
  int16_t  gain       = (int16_t)((uint16_t)p[7] | ((uint16_t)p[8] << 8));
  uint16_t duration   = (uint16_t)p[9] | ((uint16_t)p[10] << 8);
  // Absent field (message omits the byte) == 0 == the stored range byte.
  uint8_t  range_param = (param_len >= 12) ? p[11] : G6::trial_range_stored;
  if (!G6::trial_range_param_valid(range_param)) {
    showError(CE_BAD_PARAM);
    current_source_->sendResponse(TRIAL_PARAMS_CMD, 1,
                      "TRIAL_PARAMS: range must be 0 (stored) or 1-7 (range 0-6)");
    return;
  }
  uint8_t  loop_input = (param_len >= 13) ? p[12] : mode4_input_ain1;
  if (loop_input > mode4_input_ain1_minus_ain2) {
    showError(CE_BAD_PARAM);
    current_source_->sendResponse(TRIAL_PARAMS_CMD, 1,
                      "TRIAL_PARAMS: loop input must be 0 (Analog In 1) or 1 (Analog In 1 - Analog In 2)");
    return;
  }

  ArenaState target;
  switch (mode) {
    case display_mode_open_loop:   target = ArenaState::OPEN_LOOP;   break;
    case display_mode_show_frame:  target = ArenaState::SHOW_FRAME;  break;
    case display_mode_closed_loop: target = ArenaState::CLOSED_LOOP; break;
    default:
      showError(CE_BAD_PARAM);
      current_source_->sendResponse(TRIAL_PARAMS_CMD, 1,
                        "TRIAL_PARAMS: mode must be 2/3/4");
      return;
  }

  trial_range_param_ = range_param;  // set BEFORE enterPatternMode: loadFrame() applies it
  loop_input_ = loop_input;   // read by serviceClosedLoop only

  if (enterPatternMode(target, pattern_id, frame_rate, gain, init_pos, duration)) {
    // The CMD record keeps only the first 8 parameter bytes: put the loop
    // input and the whole gain of a closed-loop trial in the log.
    if (target == ArenaState::CLOSED_LOOP) {
      Telemetry::state(Telemetry::ST_LOOP_CONFIG, loop_input, (uint16_t)gain);
    }
    current_source_->sendResponse(TRIAL_PARAMS_CMD, 0, "");
  } else {
    // enterPatternMode already raised the error glyph (ERROR_DISPLAY; it
    // parks in ALL_OFF when the glyph expires). The trial FAILED to start,
    // so its declared range must not stay armed: openPattern() may have
    // succeeded before loadFrame failed, leaving the pattern open — a 0x70
    // during the glyph window would otherwise display at the failed trial's
    // range (review finding on PR #37).
    trial_range_param_ = G6::trial_range_stored;
    current_source_->sendResponse(TRIAL_PARAMS_CMD, 1,
                      last_load_error_ == CE_OLD_PATTERN
                          ? "TRIAL_PARAMS: the pattern stores a duty, not a range (old file): rewrite it or name a range"
                          : loadFailedText("TRIAL_PARAMS"));
  }
}

// ---------------------------------------------------------------------------
// set-frame-position (0x70) — Mode 3: show a specific frame of the open pattern.
// ---------------------------------------------------------------------------

void CommandProcessor::handleSetFramePosition(const ParsedCommand &cmd) {
  ++Health::stats.cmd70_count;  // every 0x70 received, rejected or not (#50)
  uint8_t param_len = cmd.data[0] - 1;
  if (param_len < 2) {
    showError(CE_BAD_PAYLOAD_LEN);
    current_source_->sendResponse(SET_FRAME_POSITION_CMD, 1,
                      "SET_FRAME_POSITION too short");
    return;
  }
  uint16_t index = (uint16_t)cmd.data[2] | ((uint16_t)cmd.data[3] << 8);

  if (!sd_.patternOpen()) {
    showError(CE_BAD_PARAM);
    current_source_->sendResponse(SET_FRAME_POSITION_CMD, 1,
                      "SET_FRAME_POSITION: no pattern selected (send trial-params first)");
    return;
  }
  if (index >= frame_count_) {
    showError(CE_BAD_PARAM);
    current_source_->sendResponse(SET_FRAME_POSITION_CMD, 1,
                      "SET_FRAME_POSITION: index out of range");
    return;
  }

  // FREE-RUNNING REFRESH (2026-09-13). Wedges #2-#5 all died in this handler;
  // #5 was caught by the watchdog at IntervalTimer::end()'s `channel->TCTRL = 0`
  // (prev_breadcrumb OP_CMD_DISARM/0x70, wdog_pc 0x212f4): the main loop blocked
  // on a peripheral-bus store to the PIT, and USB/SD went silent behind it.
  // Every 0x70 used to disarm + re-arm the refresh timer, which also RESTARTED
  // the refresh period on each command — at 286 Hz commands vs a 300 Hz
  // refresh the tick rarely fired before the next restart (~20 displayed
  // frames/s). The timer is now left running: this handler only validates,
  // loads the frame, sets the state and replies. The PIT is touched once, on
  // entering SHOW_FRAME from another state or when the refresh rate differs
  // (armRefreshTimer is idempotent), and disarmed only by STOP/ALL_OFF/ALL_ON/
  // glyph/trial-start paths as before.
  //
  // Buffer safety. Blocking builds: SpiManager::refreshISR only sets
  // refreshFlag; the transfer (transmitOnRefresh -> transferFrame) and
  // loadFrame (SD -> frame_buf_) both run in loop(), so they are serialized
  // by construction. Metronome builds: the tick interrupt sends from the
  // send's own two buffers, and frame_buf_ is copied into the inactive one in
  // the main loop (SpiManager::submitFrame), so loadFrame never writes a
  // buffer the interrupt reads. In both, the disarm never protected
  // frame_buf_. What it does protect is a GEOMETRY change (block_byte_count_
  // updated before the buffer is refilled) — that only happens on pattern
  // open / ALL_ON / glyph / stream size change, and those paths keep their
  // disarm+arm.
  Health::mark(Health::OP_CMD_PRELOAD, SET_FRAME_POSITION_CMD);
  // SD fast path B (2026-09-13): the requested frame is already in frame_buf_
  // (same index, loaded by a successful loadFrame, not overwritten since) →
  // answer without an SD read. ~24 % of Mode-3 commands repeat the index; each
  // saved read is one fewer card operation feeding the card's read-count
  // maintenance (the 30–90 ms stalls). The held buffer already carries this
  // trial's range, the live panel display mode and the AO outputs.
  // Only when the refresh timer is actually running at the current rate: a
  // previous arm failure must be retried by the normal path, never hidden
  // behind a cached-frame success (Codex review, blocking).
  if (sd_skip_same_index_ && state_ == ArenaState::SHOW_FRAME && frame_buf_is_frame_ && sd_cache_ok_
      && index == cur_frame_index_ && spi_.refreshArmedAt(refresh_rate_hz_)) {
    ++Health::stats.cmd70_same_index;
    Health::mark(Health::OP_CMD_RESPOND, SET_FRAME_POSITION_CMD);
    current_source_->sendResponse(SET_FRAME_POSITION_CMD, 0, "");
    return;
  }
  cur_frame_index_ = index;
  pending_req_us_    = last_cmd_rx_us_;  // FRAME.req_age_us: this command's dispatch time
  pending_req_valid_ = true;
  if (!loadFrame(cur_frame_index_)) {
    Health::mark(Health::OP_CMD_RESPOND, SET_FRAME_POSITION_CMD);
    current_source_->sendResponse(SET_FRAME_POSITION_CMD, 1,
                      "SET_FRAME_POSITION: frame read failed");
    return;
  }
  if (state_ != ArenaState::SHOW_FRAME) {
    Telemetry::state(Telemetry::ST_STATE_CHANGE, (uint8_t)ArenaState::SHOW_FRAME, pattern_id_);
  }
  state_ = ArenaState::SHOW_FRAME;
  if (!refresh_rate_explicit_) refresh_rate_hz_ = defaultRefreshFor(block_byte_count_);
  if (!spi_.refreshArmedAt(refresh_rate_hz_)) {   // state entry or rate change only
    Health::mark(Health::OP_CMD_ARM, SET_FRAME_POSITION_CMD);
    if (!spi_.armRefreshTimer(refresh_rate_hz_)) {
      // No timer → the frame would never be transferred; do not acknowledge a
      // display state that cannot display (Codex E8). STATE(timer_fail) recorded.
      // The state goes back to ALL_OFF: nothing may report a running display.
      enterAllOff();
      Health::mark(Health::OP_CMD_RESPOND, SET_FRAME_POSITION_CMD);
      current_source_->sendResponse(SET_FRAME_POSITION_CMD, 1,
                        "SET_FRAME_POSITION: refresh timer unavailable");
      return;
    }
  }
  Health::mark(Health::OP_CMD_RESPOND, SET_FRAME_POSITION_CMD);
  current_source_->sendResponse(SET_FRAME_POSITION_CMD, 0, "");
}

// ---------------------------------------------------------------------------
// V2 PSRAM display (0x3A, show one stored frame) — LAB-41/42.
//
// A TEST COMMAND. It addresses the panels' stored frames by a flat index and
// knows nothing about patterns (frame groups, start position, direction); the
// host steps through frames by sending the command again. A command set for
// experiments comes with the panel storage work.
//
// The panel holds the frames in its own PSRAM (loaded locally for the demo).
// We synthesize a frame of identical V2 "display PSRAM index N at range R"
// blocks (panel opcodes 0x60-0x63, 5 bytes; one per panel, all the same index
// → whole arena shows frame N) and let the refresh timer retransmit it.
//
// The range is a REQUIRED last byte of the host command (issue #40): a
// command of any other length is refused with the bad-payload-length glyph,
// like every malformed command, and a range above the largest one with the
// bad-parameter glyph. The index-only panel opcodes 0x50-0x53 (byte stored
// with the frame) are never sent. The controller-side auto-advance
// command PSRAM_PLAY (0x3B) was removed with that change.
// ---------------------------------------------------------------------------

void CommandProcessor::buildPsramFrame(uint16_t index, uint8_t range) {
  invalidateFrameBuf();
  memset(frame_buf_, 0, sizeof(frame_buf_));
  frame_buf_[0] = 'F';
  frame_buf_[1] = 'R';
  frame_buf_[2] = (uint8_t)(index & 0xFF);
  frame_buf_[3] = (uint8_t)(index >> 8);

  // The opcode carries the panel display mode as it is now; a later
  // SET_PANEL_DISPLAY_MODE rewrites it in the buffered frame (patchDispMode()).
  uint8_t cmd_id = G6::disp_opcode_with_mode(G6::cmd_disp_psram_range_oneshot,
                                             panel_disp_mode_);
  for (uint8_t p = 0; p < ArenaRows::panels(); ++p) {
    uint8_t *block = frame_buf_ + stream_frame_prefix_byte_count
                     + (uint32_t)p * G6::block_byte_count_psram_range;
    G6::build_psram_index_block(block, index, cmd_id, range);
  }
  block_byte_count_ = G6::block_byte_count_psram_range;
  frame_byte_count_ = (uint16_t)(stream_frame_prefix_byte_count
                                 + ArenaRows::panels() * block_byte_count_);
}

void CommandProcessor::handleDisplayPsramIndex(const ParsedCommand &cmd) {
  uint8_t param_len = cmd.data[0] - 1;
  if (param_len != 3) {
    showError(CE_BAD_PAYLOAD_LEN);
    current_source_->sendResponse(DISPLAY_PSRAM_INDEX_CMD, 1, "DISPLAY_PSRAM needs index(2) range(1)");
    return;
  }
  uint16_t index = (uint16_t)cmd.data[2] | ((uint16_t)cmd.data[3] << 8);
  uint8_t  range = cmd.data[4];
  if (!G6::range_valid(range)) {
    showError(CE_BAD_PARAM);
    current_source_->sendResponse(DISPLAY_PSRAM_INDEX_CMD, 1, kRangeRefusedText);
    return;
  }

  // free-running refresh: no disarm per command; the arm below is idempotent
  buildPsramFrame(index, range);
  endTrial();                    // this display is not that trial
  if (state_ != ArenaState::PSRAM_PLAY) {
    Telemetry::state(Telemetry::ST_STATE_CHANGE, (uint8_t)ArenaState::PSRAM_PLAY, 0);
  }
  state_ = ArenaState::PSRAM_PLAY;
  if (!refresh_rate_explicit_) refresh_rate_hz_ = defaultRefreshFor(block_byte_count_);
  if (!spi_.armRefreshTimer(refresh_rate_hz_)) {
    // Nothing would reach the panels: dark, and not acknowledged.
    enterAllOff();
    current_source_->sendResponse(DISPLAY_PSRAM_INDEX_CMD, 1, "refresh timer unavailable");
    return;
  }
  current_source_->sendResponse(DISPLAY_PSRAM_INDEX_CMD, 0, "");
  DBG_PRINTF("[cmd] DISPLAY_PSRAM index=%u range=%u\n", (unsigned)index, (unsigned)range);
}

// ---------------------------------------------------------------------------
// serviceDisconnects: called every loop() iteration, before the per-
// transfer service functions. PR #27 review point 5: a TCP client can
// disconnect out from under an active 0x84/0x85/0x8A transfer, and
// NetworkManager::serviceTcp() will happily accept a brand-new client on
// the very same source afterward. Without this check, dl_/ul_/ar_active_
// stay set with a stale dl_/ul_/ar_source_ pointer, so the NEW client's
// bytes (or, for downloads/archives, its next command) get fed into or
// blocked by a transfer it never started. isConnected() defaults to true
// on MessageSource (serial has no equivalent failure mode, matching the
// review's USB exclusion), so this is a no-op for serial_-owned transfers.
// ---------------------------------------------------------------------------

void CommandProcessor::serviceDisconnects() {
  if (dl_active_ && !dl_source_->isConnected()) endDownload();
  if (ul_active_ && !ul_source_->isConnected()) abortUpload();
  if (ar_active_ && !ar_source_->isConnected()) abortArchive();
  // The I2C transaction itself runs to its end; only the reply is dropped.
  if (i2c_pending_ && i2c_source_ && !i2c_source_->isConnected()) i2c_source_ = nullptr;
}

// ---------------------------------------------------------------------------
// Qwiic I2C bridge (0xB0 / 0xB1), deferred reply.
//
// The handlers validate the request, start it in QwiicBus, and return without
// a reply. serviceI2c() runs every loop(): it lets QwiicBus enforce its
// timeouts and, once the transaction has a result, sends the reply through
// the source that asked and writes the telemetry CMD record. Until then that
// source's next command stays queued (processCommand() skips it), so replies
// keep the order of the requests and a host may pipeline transfers.
// ---------------------------------------------------------------------------

void CommandProcessor::deferI2cReply(uint8_t cmd, uint32_t t_rx_us, const uint8_t *req, uint8_t req_len) {
  i2c_pending_  = true;
  i2c_source_   = current_source_;
  i2c_cmd_      = cmd;
  i2c_t_rx_us_  = t_rx_us;
  i2c_req_len_  = req_len;
  const uint8_t keep = req_len < sizeof(i2c_req_) ? req_len : (uint8_t)sizeof(i2c_req_);
  memcpy(i2c_req_, req, keep);
}

void CommandProcessor::serviceI2c() {
  QwiicBus::poll();
  if (!i2c_pending_ || !QwiicBus::done()) return;

  // Reply status. A scan reports every failure as 4.
  uint8_t st = QwiicBus::status();
  if (i2c_cmd_ == GET_I2C_SCAN_CMD && st != QwiicBus::kOk) st = QwiicBus::kBusError;
  if (i2c_source_ != nullptr) {
    current_source_ = i2c_source_;
    if (st != QwiicBus::kOk) {
      const char *msg = (i2c_cmd_ == GET_I2C_SCAN_CMD) ? "I2C bus error/timeout during scan"
                      : (st == QwiicBus::kNack)        ? "I2C NACK"
                      : (st == QwiicBus::kShortRead)   ? "I2C short read"
                                                       : "I2C bus error/timeout";
      current_source_->sendResponse(i2c_cmd_, st, msg);
    } else if (i2c_cmd_ == GET_I2C_SCAN_CMD) {
      uint8_t payload[1 + QwiicBus::kReadMax];
      const uint8_t count = QwiicBus::dataLen();
      payload[0] = count;
      memcpy(payload + 1, QwiicBus::data(), count);
      current_source_->sendResponse(i2c_cmd_, 0, payload, (size_t)1 + count);
    } else if (QwiicBus::dataLen() == 0) {
      current_source_->sendResponse(i2c_cmd_, 0, "");
    } else {
      current_source_->sendResponse(i2c_cmd_, 0, QwiicBus::data(), QwiicBus::dataLen());
    }
    current_source_ = nullptr;
  }
  // Recorded even when the client is gone: the bytes still went to the device.
  Telemetry::cmd(i2c_t_rx_us_, i2c_cmd_, st, i2c_req_, i2c_req_len_);
  DBG_PRINTF("[cmd] i2c 0x%02X done status=%u len=%u\n",
             (unsigned)i2c_cmd_, (unsigned)st, (unsigned)QwiicBus::dataLen());
  QwiicBus::release();
  i2c_pending_ = false;
  i2c_source_ = nullptr;
}

// ---------------------------------------------------------------------------
// Display service — called every loop iteration
// ---------------------------------------------------------------------------

#ifdef PERF_ASYNC_FRAME
// Metronome builds. The spread send (SpiManager) puts the frame on the wire
// from the tick interrupt; this only hands frame_buf_ over:
//   - at once when the buffer changed (frame_dirty_), replacing a frame that
//     still waits for its frame boundary;
//   - once per frame period otherwise, when the last hand-over was taken. It
//     costs one copy and means a change to frame_buf_ that did not mark it
//     dirty still reaches the panels a frame later, instead of never.
// The send reports when the first pair of a frame it took went on the wire;
// handlePresented() turns that into the presentation accounting and the
// FRAME record. A hand-over reads that report in the step that takes the
// staging buffer back (`before`), so the frame handed over last is accounted
// for before its metadata (sub_) is replaced: it either started (reported
// here) or was replaced before its frame boundary (`replaced`).
void CommandProcessor::transmitOnRefresh() {
  notePresented();
  if (!spi_.refreshArmed() || frame_byte_count_ <= stream_frame_prefix_byte_count) return;
  const bool dirty = frame_dirty_;
  if (!dirty && spi_.stagedPending()) return;
  const uint32_t tag = dirty ? frame_tag_ + 1 : frame_tag_;
  bool replaced = false;
  SpiManager::Presented before;
  const bool taken = spi_.submitFrame(frame_buf_, block_byte_count_, tag, &replaced, &before);
  if (before.any) handlePresented(before);
  if (!taken || !dirty) return;
  // The frame this one replaced never started going out.
  if (replaced && sub_.is_frame && !sub_.presented && superseded_pending_ < 0xFF) ++superseded_pending_;
  frame_dirty_ = false;
  frame_tag_ = tag;
  sub_.tag = tag;
  sub_.frame_index = cur_frame_index_;
  sub_.pattern = pattern_id_;
  sub_.sd_us = Health::stats.last_sd_read_us;
  sub_.req_us = frame_req_us_;
  sub_.src_flags = frame_src_flags_;
  sub_.is_frame = frame_buf_is_frame_;
  sub_.presented = false;
}

void CommandProcessor::notePresented() {
  SpiManager::Presented p;
  if (spi_.takePresented(p)) handlePresented(p);
}

// The send was disarmed or stopped. A frame that was still waiting for its
// frame boundary never goes out: it is the one handed over last (sub_), and
// it is counted once (FRAME.superseded). A frame that had started is sent to
// its last pair and reports as presented.
void CommandProcessor::noteSendStopped() {
  notePresented();
  playback_rebase_ = false;   // whatever display follows sets it again if it needs it
  if (spi_.takeDroppedStaged() && sub_.is_frame && !sub_.presented) {
    if (superseded_pending_ < 0xFF) ++superseded_pending_;
    sub_.presented = true;   // accounted
  }
}

// A frame started going out. Only the frame handed over last (sub_) is
// accounted: an older tag is a frame sent again.
void CommandProcessor::handlePresented(const SpiManager::Presented &pr) {
  const uint32_t t_us = pr.t_us;
  if (pr.tag != sub_.tag) return;
  if (playback_rebase_) {
    // First frame of a pattern display. The frame clock of the sender started
    // with it, so every later frame boundary is a whole number of refresh
    // periods after t_us. The playback clock (serviceOpenLoop) is set
    // playbackLeadUs() (0.5 ms) ahead of those boundaries: the next frame,
    // read from the SD card ahead of time (readAhead), is then patched and
    // handed over (about 0.2 ms) before the boundary it is due at; a frame
    // that was not read ahead is read then (0.5 to 1.2 ms for the largest
    // frame) and goes out one refresh period late. With the clock left at the trial start, which lies just
    // before the first presentation, every read ended just after its
    // boundary: the first frame went out twice, every later frame one
    // refresh period late, and the last frame of a timed trial not at all.
    playback_rebase_ = false;
    if (refresh_rate_hz_ > 0) last_advance_us_ = t_us - playbackLeadUs();
  }
  sub_.presented = true;
  if (!frame_dirty_) buf_presented_ = true;   // the buffer still holds what went out
  // Telemetry FRAME (Telemetry.h): one record per displayed frame CHANGE —
  // t_us = the frame's first pair on the wire, spi_us = first slot to last
  // pair of the frame sent before it, sd_load_us = the readFrame that
  // produced this frame. Frames sent again are not recorded.
  if (sub_.frame_index != tel_last_frame_ || sub_.pattern != tel_last_pattern_) {
    tel_last_frame_   = sub_.frame_index;
    tel_last_pattern_ = sub_.pattern;
    const uint8_t superseded = superseded_pending_;
    superseded_pending_ = 0;
    Telemetry::frame(t_us, sub_.frame_index, sub_.pattern, sub_.sd_us, pr.prev_us,
                     t_us - sub_.req_us, superseded, sub_.src_flags);
  }
}
#else
void CommandProcessor::transmitOnRefresh() {
  if (spi_.refreshFlag) {
    uint32_t t0 = micros();
    spi_.refreshFlag = false;
    spi_.transferFrame(frame_buf_, block_byte_count_);
    buf_presented_ = true;  // presentation accounting runs on EVERY transfer, not only on recorded changes
    // Telemetry FRAME (Telemetry.h): one record per displayed frame CHANGE —
    // t_us = start of the SPI push (what the panels latch), spi_us = its
    // duration, sd_load_us = the readFrame that produced this frame. Held
    // frames (same index + pattern re-sent every refresh tick) are not
    // recorded, so a 300 Hz refresh of a static frame costs nothing.
    if (cur_frame_index_ != tel_last_frame_ || pattern_id_ != tel_last_pattern_) {
      tel_last_frame_   = cur_frame_index_;
      tel_last_pattern_ = pattern_id_;
      const uint8_t superseded = superseded_pending_;  // buffers replaced before any transfer since the last record
      superseded_pending_ = 0;
      Telemetry::frame(t0, cur_frame_index_, pattern_id_,
                       Health::stats.last_sd_read_us, micros() - t0,
                       t0 - frame_req_us_,                       // dispatch/decision → SPI start
                       superseded, frame_src_flags_);
    }
  }
}

void CommandProcessor::notePresented() {}
void CommandProcessor::noteSendStopped() {}
#endif  // PERF_ASYNC_FRAME

// frame_buf_ is about to get new content. Counts the frame it held as
// superseded when that frame never went out, and marks the buffer changed.
void CommandProcessor::noteBufferReplaced() {
#ifdef PERF_ASYNC_FRAME
  notePresented();
  // Never handed to the send. (A frame handed over and replaced there before
  // its frame boundary is counted at the hand-over, transmitOnRefresh.)
  const bool unsent = frame_buf_is_frame_ && frame_dirty_;
#else
  const bool unsent = frame_buf_is_frame_ && !buf_presented_;
#endif
  if (unsent && superseded_pending_ < 0xFF) ++superseded_pending_;
  frame_dirty_ = true;
  buf_presented_ = false;
}

void CommandProcessor::serviceDisplay() {
  // A panel pair that cannot finish stops the main loop here (watchdog
  // reset), whatever the display state: a static display hands nothing over.
  spi_.checkStall();
  // Service time-based AO LUT regardless of display state (independent of frames).
  if (ao_lut_len_ > 0 && ao_lut_mode_ == 1 && ao_lut_step_hz_ > 0) {
    uint32_t now = micros();
    uint32_t period_us = 1000000UL / ao_lut_step_hz_;
    if (now - ao_lut_last_us_ >= period_us) {
      ao_lut_last_us_ += period_us;
      ao_lut_idx_ = (uint16_t)((ao_lut_idx_ + 1) % ao_lut_len_);
      applyAoLut(ao_lut_idx_);
    }
  }

  serviceTrialTimer();

  switch (state_) {
    case ArenaState::ALL_OFF:
      break;

    case ArenaState::ALL_ON:
    case ArenaState::STREAMING_FRAME:
    case ArenaState::SHOW_FRAME:
      transmitOnRefresh();
      break;

    case ArenaState::OPEN_LOOP:
      serviceOpenLoop();
      transmitOnRefresh();
      break;

    case ArenaState::CLOSED_LOOP:
      serviceClosedLoop();
      transmitOnRefresh();
      break;

    case ArenaState::PSRAM_PLAY:
      transmitOnRefresh();
      break;

    case ArenaState::ERROR_DISPLAY:
      transmitOnRefresh();
      if ((int32_t)(millis() - error_until_ms_) >= 0) {
        enterAllOff();  // glyph held long enough → revert to a safe dark state
      }
      break;
  }
}

// trial_params (0x08) Duration field: controller-run auto-stop. Checked every
// serviceDisplay() call regardless of state_, so a trial started in any of
// Modes 2/3/4 reverts to ALL_OFF on its own even if the host never sends a
// follow-up stop command.
void CommandProcessor::serviceTrialTimer() {
  if (trial_end_ms_ == 0) return;
  if ((int32_t)(millis() - trial_end_ms_) < 0) return;
  trial_end_ms_ = 0;
  enterAllOff();  // revert to a safe state, like G4
}

// ---------------------------------------------------------------------------
// serviceDownload — one GET_PATTERN_FILE (0x84) chunk per loop() call.
//
// Issue #16 fixes 1-3: the old handler streamed the whole file inline inside
// processCommand(), blocking net_.serviceTcp(), serial_.serviceUsb(),
// serviceDisplay(), and both flushResponses() for the entire transfer (fix 2).
// This drains one ~4 KB chunk per call instead, so those all keep running.
//
// dl_deadline_ resets on every successfully drained chunk rather than being
// set once for the whole transfer (fix 3), so a slow-but-progressing host
// doesn't trip the idle ceiling just because the transfer runs long. A short
// return from sendRaw() (fix 1's stall bound) means the host has stopped
// draining — abort immediately rather than waiting out the idle deadline.
// ---------------------------------------------------------------------------
void CommandProcessor::serviceDownload() {
  // A 0x8C block read that stopped coming: close its file.
  if (blk_open_ && (int32_t)(millis() - blk_deadline_) >= 0) endBlockRead();
  if (!dl_active_) return;

  if ((int32_t)(millis() - dl_deadline_) >= 0) {
    DBG_PRINTF("[cmd] get-pattern-file idle TIMEOUT, %lu bytes remaining\n",
               (unsigned long)dl_remaining_);
    endDownload();
    return;
  }

  if (dl_remaining_ == 0) {
    endDownload();
    return;
  }

  static uint8_t chunk[4096];
  size_t to_read = (dl_remaining_ < sizeof(chunk)) ? (size_t)dl_remaining_ : sizeof(chunk);
  // File::read() returns int: -1 on I/O error, 0 on EOF, else bytes read.
  // Check the sign BEFORE narrowing to size_t — casting -1 straight to
  // size_t (as an earlier version of this code did) yields SIZE_MAX, which
  // then gets handed to sendRaw() as the length of a 4096-byte buffer:
  // an out-of-bounds read that crashes/reboots the controller instead of
  // cleanly aborting the download.
  int rd = dl_file_.read(chunk, to_read);
  if (rd <= 0) {  // unexpected EOF/read error before dl_remaining_ hit 0
    DBG_PRINTF("[cmd] get-pattern-file EOF/read-error rd=%d, %lu bytes remaining\n",
               rd, (unsigned long)dl_remaining_);
    endDownload();
    return;
  }
  size_t n = (size_t)rd;

  size_t sent = dl_source_->sendRaw(chunk, n);
  if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
  dl_remaining_ -= sent;
  if (sent < n) {
    DBG_PRINTF("[cmd] get-pattern-file STALL sent=%lu/%lu, %lu bytes remaining\n",
               (unsigned long)sent, (unsigned long)n, (unsigned long)dl_remaining_);
    endDownload();
    return;
  }

  dl_deadline_ = millis() + kDownloadIdleTimeoutMs;
  if (dl_remaining_ == 0) {
    endDownload();
  }
}

// Common teardown for serviceDownload(), on completion, timeout, read error,
// stall, or (PR #27 review point 5) the owning source disconnecting. No
// response is sent either way: the header response already promised the
// file's total size; the client infers success or failure from how many
// bytes it actually received.
void CommandProcessor::endDownload() {
  dl_file_.close();
  dl_active_ = false;
}

// The file a GET_PATTERN_BLOCK (0x8C) read left open: closed by any other
// command, by an error, and after kBlockIdleMs without a block request.
void CommandProcessor::endBlockRead() {
  if (!blk_open_) return;
  blk_file_.close();
  blk_open_ = false;
  blk_idx_  = 0;
}

// ---------------------------------------------------------------------------
// serviceUpload — one SET_PATTERN_FILE (0x85) chunk per loop() call.
//
// Mirrors serviceDownload() above (issue #16): reads+writes one ~4 KB chunk
// per call instead of blocking inside processCommand() for the whole
// transfer, and ul_deadline_ resets on every chunk actually read off the
// wire rather than staying fixed from the start, so a slow-but-progressing
// host doesn't trip the idle ceiling just because the transfer runs long.
//
// Unlike the download side, a failure here (idle timeout or SD write error)
// doesn't mean the transfer can just stop: the host already committed to
// sending total_len bytes, and whatever it hasn't sent yet will still land
// on the wire and get misparsed as a bogus command unless something reads
// and discards it first. ul_phase_'s kDraining value is that second phase:
// same chunked service loop, just discarding instead of writing, with its
// own bound (kUploadDrainTimeoutMs) since by then the transfer is already a
// lost cause and this is purely resync, not recovery. See the ul_* fields'
// comment in CommandProcessor.h (PR #27 review point 3) for why this is an
// explicit phase transition rather than a bool checked at two sites: an
// earlier version of this function used the latter and, on the FIRST
// write-phase timeout, fell straight into the same "give up" response this
// function now only reaches on a SECOND (drain-phase) timeout, never
// reading the bytes still in flight, so they landed on the wire and got
// misparsed as bogus commands once the source was freed up.
// ---------------------------------------------------------------------------
void CommandProcessor::serviceUpload() {
  if (!ul_active_) return;

  if (ul_phase_ == UploadPhase::kWriting) {
    if ((int32_t)(millis() - ul_deadline_) >= 0) {
      // First (write-phase) timeout: transition into draining instead of
      // finalizing here. ul_drain_deadline_ is an absolute cap from now,
      // not idle-reset; see the field comment in CommandProcessor.h.
      ul_file_.close();
      SD.remove(ul_path_);
      ul_fail_status_ = 1;
      strncpy(ul_fail_msg_, "Upload timeout", sizeof(ul_fail_msg_) - 1);
      ul_phase_ = UploadPhase::kDraining;
      ul_drain_deadline_ = millis() + kUploadDrainTimeoutMs;
      return;
    }
  } else {  // kDraining
    if ((int32_t)(millis() - ul_drain_deadline_) >= 0) {
      // Draining also timed out — give up on resync too; the next framed
      // byte the parser sees may be garbage, but continuing to wait
      // indefinitely isn't better.
      ul_source_->sendResponse(SET_PATTERN_FILE_CMD, ul_fail_status_, ul_fail_msg_);
      ul_active_ = false;
      ul_source_->commandConsumed();
      return;
    }
  }

  static uint8_t chunk[4096];
  size_t want = (ul_remaining_ < sizeof(chunk)) ? (size_t)ul_remaining_ : sizeof(chunk);
  size_t got = ul_source_->readBulkBytes(chunk, want);
  if (got) DioPair::hostActivity();    // bytes from the host: PWM host timeout (DioPair.h)
  if (got == 0) return;  // nothing new this tick; the checks above cover staleness

  if (ul_phase_ == UploadPhase::kWriting) {
    size_t written = ul_file_.write(chunk, got);
    if (written != got) {
      ul_file_.close();
      SD.remove(ul_path_);
      ul_fail_status_ = 1;
      strncpy(ul_fail_msg_, "SD write error (card full?)", sizeof(ul_fail_msg_) - 1);
      ul_phase_ = UploadPhase::kDraining;
      ul_drain_deadline_ = millis() + kUploadDrainTimeoutMs;
    }
  }
  ul_remaining_ -= (uint32_t)got;
  // kDraining's deadline is an absolute cap set once above, not reset here.
  if (ul_phase_ == UploadPhase::kWriting) {
    ul_deadline_ = millis() + kUploadIdleTimeoutMs;
  }

  if (ul_remaining_ == 0) {
    switch (ul_phase_) {
      case UploadPhase::kDraining:
        ul_source_->sendResponse(SET_PATTERN_FILE_CMD, ul_fail_status_, ul_fail_msg_);
        break;
      case UploadPhase::kWriting: {
        uint32_t elapsed_ms = millis() - ul_start_ms_;
        uint32_t kbps = elapsed_ms > 0 ? (uint32_t)(ul_total_ / elapsed_ms) : 0;
        DBG_PRINTF("[cmd] set-pattern-file idx=%u wrote %lu bytes in %lu ms (%lu kB/s) to %s\n",
                   (unsigned)ul_idx_, (unsigned long)ul_total_,
                   (unsigned long)elapsed_ms, (unsigned long)kbps, ul_path_);
        ul_file_.close();
        ul_source_->sendResponse(SET_PATTERN_FILE_CMD, 0, "");
        break;
      }
    }
    ul_active_ = false;
    ul_source_->commandConsumed();
  }
}

// Teardown for an upload whose owning source disconnected (PR #27 review
// point 5), distinct from serviceUpload()'s own timeout/error paths: those
// still expect the host to resume (kWriting -> kDraining) or have already
// finished, so they respond and consume normally. A disconnected source has
// nothing left to respond to and nothing left to resync, so this always
// deletes the partial file and fully deactivates in one step; there's no
// draining phase to enter since no more bytes will ever arrive on this
// connection.
void CommandProcessor::abortUpload() {
  ul_file_.close();
  SD.remove(ul_path_);
  ul_active_ = false;
  ul_source_->commandConsumed();
}

void CommandProcessor::serviceOpenLoop() {
  if (frame_rate_hz_ == 0 || frame_count_ <= 1) return;  // static frame
  uint32_t rate_hz   = (frame_rate_hz_ < 0) ? (uint32_t)(-frame_rate_hz_)
                                             : (uint32_t)frame_rate_hz_;
  uint32_t period_us = microseconds_per_second / rate_hz;
  uint32_t now = micros();
#ifdef PERF_ASYNC_FRAME
  if ((now - last_advance_us_) < period_us) {
    readAhead(period_us);
    return;
  }
#else
  if ((now - last_advance_us_) < period_us) return;
#endif
#ifdef PERF_ASYNC_FRAME
  // A timed trial that ends before the next frame boundary (playbackLeadUs()
  // from here, see handlePresented): a frame read now would never go
  // out, and would be counted as superseded in the next trial. Compared in
  // microseconds, on the clock the playback uses (a trial lasts at most
  // 655 s, so the difference fits 32 bits signed).
  if (trial_end_ms_ != 0 && refresh_rate_hz_ > 0 &&
      (int32_t)(trial_end_us_ - now) < (int32_t)playbackLeadUs()) {
    return;
  }
#endif
  // The loaded frame has not reached the panels yet: hold the advance until a
  // refresh sends it. Without the hold, a frame clock that falls just after a
  // refresh tick lets the next frame replace this one unseen (bench, 400 fps
  // at 400 Hz: about 3 % of frames in the affected runs). The hold ends after
  // two frame periods, so a refresh rate below the frame rate cannot stall
  // playback; the catch-up loop below then steps over the missed frames.
  if (frame_buf_is_frame_ && !buf_presented_ && (now - frame_req_us_) < 2 * period_us) return;

  // Advance by however many whole periods have elapsed (catch up if the loop
  // was busy), then load the new frame once.
  uint16_t steps = 0;
  while ((now - last_advance_us_) >= period_us) {
    last_advance_us_ += period_us;
    if (++steps >= frame_count_) { steps = frame_count_; break; }  // clamp
  }
  int32_t idx = (int32_t)cur_frame_index_
                + (frame_rate_hz_ > 0 ? (int32_t)steps : -(int32_t)steps);
  idx %= (int32_t)frame_count_;
  if (idx < 0) idx += (int32_t)frame_count_;
  cur_frame_index_ = (uint16_t)idx;
  loadFrame(cur_frame_index_, true);
}

#ifdef PERF_ASYNC_FRAME
// The lead of the playback clock on the frame boundaries (constants.h,
// playback_lead_us), and at most half a refresh period (a refresh rate above
// 1000 /s, with few panels). The callers have checked the refresh rate.
uint32_t CommandProcessor::playbackLeadUs() const {
  const uint32_t half = (microseconds_per_second / 2u) / refresh_rate_hz_;
  return half < playback_lead_us ? half : playback_lead_us;
}

// Open-loop playback: read the frame that is due next while there is time.
//
// The playback clock asks for a frame playbackLeadUs() (0.5 ms) before the
// frame boundary it is due at (handlePresented). A read of
// a 16-level frame of 40 panels takes 0.46 ms when it follows the last one in
// the file and 0.85 to 1.2 ms when it does not (the wrap of the pattern, and
// every frame of a pattern played backwards); with the patches and the
// hand-over that was more than the 1.25 ms the clock was ahead by then, and
// the frame went out one refresh period late (bench 2026-12-30,
// debug/overnight-test-results-2026-12-30.md, finding 9). So the read is done here, in the main loop
// passes between two steps of the clock, into a buffer of its own; at the
// step loadFrame() copies it, and what is left there is the patches, the
// frame-number output and the hand-over (about 0.2 ms). Only that step takes
// the copy: a 0x70, a new trial or any other load reads the card itself, and
// Stop or any other display drops the copy (invalidateFrameBuf).
//
// One try per frame. A read that failed leaves a STATE sd_slow record with
// the error flag; the step then reads the frame itself and reports an error
// as before (a step that is for another frame, after a stall, reads that
// one). Not while the frame in frame_buf_
// still waits to be handed to the send (the read would hold that up), and not
// for a frame the step would not load because a timed trial ends first: the
// step's own rule, on the nominal time of the step. (At a frame rate that
// does not divide the refresh rate that rule lets one frame too many be
// loaded, here as there: a read that is not shown.)
void CommandProcessor::readAhead(uint32_t period_us) {
  if (ahead_state_ != kAheadNone || !frame_buf_is_frame_ || frame_dirty_) return;
  if (trial_end_ms_ != 0 && refresh_rate_hz_ > 0 &&
      (int32_t)(trial_end_us_ - (last_advance_us_ + period_us)) <
          (int32_t)playbackLeadUs()) {
    return;
  }
  int32_t idx = (int32_t)cur_frame_index_ + (frame_rate_hz_ > 0 ? 1 : -1);
  if (idx >= (int32_t)frame_count_) idx = 0;
  if (idx < 0) idx = (int32_t)frame_count_ - 1;
  uint32_t t_sd = 0;
  const uint8_t err = readFrameCounted((uint16_t)idx, ahead_buf_, sizeof(ahead_buf_), t_sd, true);
  ahead_state_  = (err == CE_NONE) ? kAheadReady : kAheadFailed;
  ahead_index_  = (uint16_t)idx;
  ahead_serial_ = sd_.openSerial();
  ahead_generation_ = sd_.generation();
  ahead_sd_us_  = t_sd;
}
#endif

// ── per-board analog-input calibration (F2) ───────────────────────────────────

void CommandProcessor::ainCalDefaults() {
  memcpy(ain_cal_.magic, "AIC2", 4);
  ain_cal_.version  = ai_cal_record_version;
  ain_cal_.adc_bits = ai_cal_adc_tag;
  for (int i = 0; i < 2; ++i) {
    ain_cal_.ch[i] = AinCalChannel{};
    ain_cal_.ch[i].deadband_mv = ai_cal_deadband_default_mv;
    ain_pending_mask_[i] = 0;
  }
  ain_cal_.crc = 0;
  ain_cal_source_ = ai_cal_source_none;
  ain_cal_mirror_ok_ = false;
  ain_cal_one_copy_ = false;
}

static uint16_t ainCalCrc(const void *rec, size_t len_without_crc) {
  return G6::crc16_ccitt_false((const uint8_t *)rec, len_without_crc);
}

// One stored copy: does it hold a complete AIC2 record? (Templates: the
// record type is private to CommandProcessor.)
template <typename Rec> static bool ainCalSlotValid(int addr) {
  Rec r;
  EEPROM.get(addr, r);
  return memcmp(r.magic, "AIC2", 4) == 0 && r.version == ai_cal_record_version &&
         r.crc == ainCalCrc(&r, sizeof(Rec) - sizeof(uint16_t));
}

// Write one copy so that it is never loadable while incomplete: spoil it first
// (first magic byte cleared, read back), write everything after that byte,
// read it back, and only then write the first magic byte. A reset or a failed
// write anywhere in between leaves a copy the loader rejects, not a mix of the
// old and new records that happens to pass the CRC.
template <typename Rec> static bool ainCalSlotWrite(int addr, const Rec &rec) {
  const uint8_t *src = (const uint8_t *)&rec;
  Rec back;
  EEPROM.get(addr, back);
  if (memcmp(&back, &rec, sizeof(Rec)) == 0) return true;   // already holds it: no wear
  EEPROM.write(addr, 0);
  if (EEPROM.read(addr) != 0) return false;
  for (size_t i = 1; i < sizeof(Rec); ++i) EEPROM.update(addr + (int)i, src[i]);
  bool ok = true;
  for (size_t i = 1; i < sizeof(Rec); ++i) ok &= EEPROM.read(addr + (int)i) == src[i];
  if (!ok) return false;                       // stays spoiled
  EEPROM.write(addr, src[0]);
  // Read the whole copy again: on this core a byte write can rebuild a flash
  // sector, so the body is checked once more after the marker is in.
  EEPROM.get(addr, back);
  if (memcmp(&back, &rec, sizeof(Rec)) == 0) return true;
  EEPROM.write(addr, 0);
  return false;
}

void CommandProcessor::ainCalLoad() {
  // Two copies, A then B (as ArenaRows): take A if it checks out, else B.
  static_assert(sizeof(AinCalRecord) <= (size_t)(ai_cal_eeprom_addr_b - ai_cal_eeprom_addr),
                "calibration record copies overlap");
  AinCalRecord r;
  const size_t body = sizeof(AinCalRecord) - sizeof(uint16_t);
  bool ok = false;
  for (int addr : { ai_cal_eeprom_addr, ai_cal_eeprom_addr_b }) {
    EEPROM.get(addr, r);
    ok = memcmp(r.magic, "AIC2", 4) == 0 && r.version == ai_cal_record_version &&
         r.crc == ainCalCrc(&r, body);
    if (ok) break;
  }
  const uint8_t points = ok ? ai_cal_points_action(r.adc_bits, ai_cal_adc_tag) : ai_cal_points_keep;
  if (points == ai_cal_points_drop_all) {
    // Points were taken at another raw scale: the mV math would be wrong, so
    // drop the points but keep the deadbands.
    DBG_PRINTF("[ain] cal record is %u-bit, firmware is %u-bit — points discarded\n",
               (unsigned)(r.adc_bits & ai_cal_adc_bits_mask), (unsigned)adc_resolution_bits);
    for (int i = 0; i < 2; ++i) r.ch[i].valid = 0;
    r.adc_bits = ai_cal_adc_tag;
  }
  // points == ai_cal_points_ch2_other_converter: same raw scale, but the
  // Analog In 2 points were taken on the other converter than this build
  // samples that input with (constants.h, ai_cal_adc_tag). They stay in
  // force: 3 to 6 mV off on the one board measured, against 100 to 150 mV of
  // the nominal scale. r.adc_bits
  // stays as stored, which is the mark (0xA7 flags bit 6, "repeat the
  // calibration of Analog In 2"); see below for a record without such points.
  if (ok) {
    // A stored record is only as trustworthy as its points: re-check each pair
    // so a damaged or implausible calibration never steers Mode 4 after a reboot.
    for (int i = 0; i < 2; ++i) {
      if (r.ch[i].deadband_mv > ai_cal_deadband_max_mv) r.ch[i].deadband_mv = ai_cal_deadband_default_mv;
      if (!r.ch[i].valid) continue;
      if (const char *why = ainCalPairProblem(r.ch[i].p[0], r.ch[i].p[1], r.ch[i].valid)) {
        DBG_PRINTF("[ain] cal ch%d dropped: %s\n", i + 1, why);
        (void)why;
        r.ch[i].valid = 0;
      }
    }
  }
  if (ok) {
    // After the checks above: without valid Analog In 2 points there is
    // nothing to mark, and the byte is this build's.
    r.adc_bits = ai_cal_byte_to_save(r.adc_bits, ai_cal_adc_tag, r.ch[1].valid != 0, false);
    if (ai_cal_ch2_repeat(r.adc_bits, ai_cal_adc_tag, r.ch[1].valid != 0)) {
      DBG_PRINTF("[ain] cal ch2 was taken on the other converter: kept, to be repeated\n");
    }
    ain_cal_ = r;
    ain_cal_source_ = ai_cal_source_eeprom;
    ain_cal_mirror_ok_ = false;  // unknown until the next save
    // `ok` came from one copy; say so if the other one is not also good.
    ain_cal_one_copy_ = !(ainCalSlotValid<AinCalRecord>(ai_cal_eeprom_addr) &&
                          ainCalSlotValid<AinCalRecord>(ai_cal_eeprom_addr_b));
    DBG_PRINTF("[ain] cal loaded: ch1 valid=%u db=%u | ch2 valid=%u db=%u\n",
               (unsigned)r.ch[0].valid, (unsigned)r.ch[0].deadband_mv,
               (unsigned)r.ch[1].valid, (unsigned)r.ch[1].deadband_mv);
  } else {
    ainCalDefaults();
    DBG_PRINTF("[ain] no calibration record in EEPROM — nominal ±10 V scale\n");
  }
}

bool CommandProcessor::ainCalSave() {
  memcpy(ain_cal_.magic, "AIC2", 4);
  ain_cal_.version = ai_cal_record_version;
  ain_cal_.crc = ainCalCrc(&ain_cal_, sizeof(AinCalRecord) - sizeof(uint16_t));
  // The loader takes copy A when it is good, else copy B. So the copy the
  // loader would use now (the old record) is written LAST: it stays intact
  // until the other copy holds the new record, complete and read back.
  //   A good:  write B, then A.   A bad: write A, then B.
  // The result is true exactly when the next boot loads the new record, and
  // false exactly when it loads the old one (or none), so the caller's RAM
  // rollback on false always matches what is stored.
  const bool a_good = ainCalSlotValid<AinCalRecord>(ai_cal_eeprom_addr);
  const int first  = a_good ? ai_cal_eeprom_addr_b : ai_cal_eeprom_addr;
  const int second = a_good ? ai_cal_eeprom_addr   : ai_cal_eeprom_addr_b;
  // Whatever the outcome, report afterward whether both copies are good.
  auto copies = [this]() {
    ain_cal_one_copy_ = !(ainCalSlotValid<AinCalRecord>(ai_cal_eeprom_addr) &&
                          ainCalSlotValid<AinCalRecord>(ai_cal_eeprom_addr_b));
  };
  if (!ainCalSlotWrite(first, ain_cal_)) { copies(); return false; }   // old copy untouched
  if (!ainCalSlotWrite(second, ain_cal_)) {
    // `second` is spoiled, `first` holds the new record. If `second` is copy A
    // and it still reads as a good (old) record, the loader would prefer it:
    // withdraw the new copy too and report the failure.
    if (second == ai_cal_eeprom_addr && ainCalSlotValid<AinCalRecord>(second)) {
      EEPROM.write(first, 0);
      copies();
      return false;
    }
    DBG_PRINTF("[ain] cal saved in one EEPROM copy only (addr %d failed)\n", second);
  }
  copies();
  ain_cal_source_ = ai_cal_source_eeprom;
  ain_cal_mirror_ok_ = ainCalMirrorSd();
  return true;
}

// FLASHMEM: cold (see the note at handleGetHealth): keeps the RAM1 code below its next 32 KB step.
FLASHMEM bool CommandProcessor::ainCalMirrorSd() {
  // Write-only JSON mirror for humans and the data record; never read back.
  if (!sd_.available()) return false;
  SD.mkdir(ai_cal_sd_dir);
  SD.remove(ai_cal_sd_path);
  File f = SD.open(ai_cal_sd_path, FILE_WRITE);
  if (!f) return false;
  bool ok = f.printf("{\"version\":%u,\"adc_bits\":%u,\"ch2_converter\":%u,\"raw_scale\":16,\"channels\":[",
                     (unsigned)ain_cal_.version, (unsigned)(ain_cal_.adc_bits & ai_cal_adc_bits_mask),
                     (unsigned)((ain_cal_.adc_bits & ai_cal_ch2_on_adc2_bit) ? 2 : 1)) > 0;
  for (int i = 0; i < 2; ++i) {
    const AinCalChannel &c = ain_cal_.ch[i];
    ok &= f.printf("%s{\"ch\":%d,\"valid\":%u,\"raw_a_x16\":%u,\"mv_a\":%d,\"raw_b_x16\":%u,\"mv_b\":%d,"
             "\"deadband_mv\":%u,\"unix_time\":%lu}",
             i ? "," : "", i + 1, (unsigned)c.valid, (unsigned)c.p[0].raw_x16, (int)c.p[0].mv,
             (unsigned)c.p[1].raw_x16, (int)c.p[1].mv, (unsigned)c.deadband_mv,
             (unsigned long)c.unix_time) > 0;
  }
  ok &= f.printf("]}\n") > 0;
  f.close();
  return ok;
}

const char *CommandProcessor::ainCalPairProblem(const AinCalPoint &a, const AinCalPoint &b,
                                                uint8_t method) {
  // The pair must span enough of the range and imply a gain and a zero near
  // the circuit's nominal values. Anything else is a mistyped voltage, leads
  // not swapped for the negative point, or a board fault — never stored.
  // The method (constants.h § ai_cal_method_*) sets the span and gain limits:
  // Analog Out reaches 0..5 V only, and its commanded value is about 2 % off.
  if (method != ai_cal_method_driven && method != ai_cal_method_ao_meter &&
      method != ai_cal_method_ao_commanded) {
    return ai_cal_bad_method_text;
  }
  const bool short_span = (method != ai_cal_method_driven);
  const bool commanded  = (method == ai_cal_method_ao_commanded);
  const int32_t min_span = short_span ? ai_cal_short_span_mv : ai_cal_min_span_mv;
  const float   gain_tol = commanded ? ai_cal_gain_tolerance_commanded : ai_cal_gain_tolerance;
  const int32_t dmv = (int32_t)b.mv - (int32_t)a.mv;
  const int32_t draw_x16 = (int32_t)b.raw_x16 - (int32_t)a.raw_x16;
  if (dmv > -min_span && dmv < min_span) {
    return short_span ? "points too close: need at least 3 V between them"
                      : "points too close: need at least 8 V between them";
  }
  if (draw_x16 == 0) return "both points read the same counts";
  const float mv_per_count = (float)dmv * 16.0f / (float)draw_x16;
  if (mv_per_count < ai_cal_nominal_mv_per_count * (1.0f - gain_tol) ||
      mv_per_count > ai_cal_nominal_mv_per_count * (1.0f + gain_tol)) {
    return commanded ? "gain off nominal by more than 5 %: wrong cable or output, or board fault"
                     : "gain off nominal by more than 3 %: voltage mistyped, leads not swapped, or board fault";
  }
  const float zero_mv = (float)a.mv + mv_per_count * (ai_cal_nominal_zero_counts - (float)a.raw_x16 / 16.0f);
  if (zero_mv < -ai_cal_zero_tolerance_mv || zero_mv > ai_cal_zero_tolerance_mv) {
    return "zero off nominal by more than 300 mV: voltage mistyped or board fault";
  }
  return nullptr;
}

bool CommandProcessor::ainSampleStats(uint8_t pin, AinSampleStats &out) const {
  // ai_cal_sample_count conversions paced evenly over ai_cal_sample_window_us.
  // Blocks for the window (200 ms): only called with the display stopped.
  // Metronome builds: each input is read on the converter the metronome
  // samples it with (Analog In 2: ADC2), so the calibration fits the samples.
  const uint32_t period_us = ai_cal_sample_window_us / ai_cal_sample_count;
  uint32_t sum = 0;
  uint64_t sum_sq = 0;
  uint16_t mn = 0xFFFF, mx = 0;
  const uint32_t t0 = micros();
  for (uint16_t i = 0; i < ai_cal_sample_count; ++i) {
    while ((uint32_t)(micros() - t0) < (uint32_t)i * period_us) {}
    int direct = 0;
    if (!ainReadDirect(pin == ain2_pin ? 1 : 0, direct)) return false;
    const uint16_t r = (uint16_t)direct;
    sum += r;
    sum_sq += (uint32_t)r * r;
    if (r < mn) mn = r;
    if (r > mx) mx = r;
  }
  const double n = (double)ai_cal_sample_count;
  const double mean = (double)sum / n;
  double var = (double)sum_sq / n - mean * mean;
  if (var < 0.0) var = 0.0;
  double sd16 = sqrt(var) * 16.0;
  if (sd16 > 65535.0) sd16 = 65535.0;
  out.mean_x16 = (uint16_t)lround(mean * 16.0);
  out.sd_x16 = (uint16_t)lround(sd16);
  out.min = mn;
  out.max = mx;
  out.n = ai_cal_sample_count;
  return true;
}

float CommandProcessor::ainMv(uint8_t ch, int raw) const {
  return ainMvX16(ch, (float)raw * 16.0f);
}

float CommandProcessor::ainMvX16(uint8_t ch, float raw_x16) const {
  const AinCalChannel &c = ain_cal_.ch[(ch == 2) ? 1 : 0];
  if (c.valid) {
    // Line through the two committed points (raw in counts x 16).
    const float a = (float)((int32_t)c.p[1].mv - (int32_t)c.p[0].mv) /
                    (float)((int32_t)c.p[1].raw_x16 - (int32_t)c.p[0].raw_x16);
    return (float)c.p[0].mv + a * (raw_x16 - (float)c.p[0].raw_x16);
  }
  return ainVoltsFromRaw(raw_x16 / 16.0f) * 1000.0f;  // nominal ±10 V scale
}

void CommandProcessor::ainConfigReply(uint8_t command_byte) {
  const AinSampler::Stats st = AinSampler::stats();
  const uint16_t log_hz = AinSampler::logRateHz();
  const uint8_t flags = (uint8_t)((AinSampler::running() ? ain_config_flag_sampling : 0) |
                                  (AinSampler::running() && log_hz && Telemetry::enabled() ? ain_config_flag_recording : 0));
  uint8_t p[ain_config_reply_byte_count];
  p[0] = ain_config_reply_version;
  p[1] = AinSampler::activeMask();
  p[2] = (uint8_t)AinSampler::kSampleRateHz; p[3] = (uint8_t)(AinSampler::kSampleRateHz >> 8);
  p[4] = (uint8_t)log_hz;                    p[5] = (uint8_t)(log_hz >> 8);
  p[6] = flags;
  for (int i = 0; i < 4; ++i) {
    p[7 + i]  = (uint8_t)(st.samples >> (8 * i));
    p[11 + i] = (uint8_t)(st.missed >> (8 * i));
    p[15 + i] = (uint8_t)(st.log_lost >> (8 * i));
  }
  p[19] = (uint8_t)st.isr_max_us; p[20] = (uint8_t)(st.isr_max_us >> 8);
  current_source_->sendResponse(command_byte, 0, p, sizeof(p));
}

void CommandProcessor::serviceAnalogIn() {
  // Move queued log samples (AinSampler.h) into the telemetry ring: one STATE
  // record per active channel, mean of the log interval as calibrated mV.
  // Samples are taken off the queue even while telemetry events are off (they
  // are then dropped here, uncounted). The calibration applied is the one in
  // force when the sample is written, not when it was taken.
  AinSampler::LogSample s;
  for (uint8_t budget = ain_log_drain_budget; budget && AinSampler::popLog(s); --budget) {
    for (int i = 0; i < 2; ++i) {
      if (!(s.mask & (1u << i))) continue;
      float v = ainMvX16((uint8_t)(i + 1), (float)s.mean_x16[i]);
      if (!isfinite(v)) v = 0.0f;
      if (v > 32767.0f) v = 32767.0f;
      if (v < -32768.0f) v = -32768.0f;
      uint8_t code = (uint8_t)(i + 1);
      if (ain_cal_.ch[i].valid) code |= Telemetry::kAinCodeCalibrated;
      if (s.min[i] <= ain_over_range_guard_counts ||
          s.max[i] >= (uint16_t)(adc_full_scale_counts - ain_over_range_guard_counts)) {
        code |= Telemetry::kAinCodeClipped;
      }
      Telemetry::stateAt(s.t_us, Telemetry::ST_AIN_SAMPLE, code, (uint16_t)(int16_t)lroundf(v));
    }
  }
}

uint8_t CommandProcessor::ainFlags() const {
  // The bit tells a host this build's raw scale is 12-bit (vs the 10-bit F0
  // firmware, which sent no flags byte at all); the resolution is a build
  // constant, so the bit is always set here.
  static_assert(adc_resolution_bits == 12, "ain_flag_12bit advertises a 12-bit raw scale");
  uint8_t f = ain_flag_12bit;
  if (ain_cal_.ch[0].valid) f |= ain_flag_ch1_calibrated;
  if (ain_cal_.ch[1].valid) f |= ain_flag_ch2_calibrated;
  return f;
}

void CommandProcessor::ainCalReply(uint8_t command_byte) {
  uint8_t p[ai_cal_reply_byte_count];
  p[0] = ain_cal_.version;
  p[1] = (uint8_t)(ain_cal_.adc_bits & ai_cal_adc_bits_mask);   // the converter bit is not on the wire
  p[2] = ain_cal_source_;
  p[3] = (uint8_t)((ain_cal_mirror_ok_ ? ai_cal_flag_sd_mirror_ok : 0) |
                   (ain_cal_one_copy_ ? ai_cal_flag_one_eeprom_copy : 0) |
                   (ai_cal_ch2_repeat(ain_cal_.adc_bits, ai_cal_adc_tag, ain_cal_.ch[1].valid != 0)
                        ? ai_cal_flag_ch2_repeat : 0) |
                   ((ain_pending_mask_[0] & 0x03) << 1) | ((ain_pending_mask_[1] & 0x03) << 3));
  for (int i = 0; i < 2; ++i) {
    const AinCalChannel &c = ain_cal_.ch[i];
    uint8_t *q = p + 4 + i * 15;
    q[0] = c.valid;
    q[1] = (uint8_t)c.p[0].raw_x16;      q[2] = (uint8_t)(c.p[0].raw_x16 >> 8);
    q[3] = (uint8_t)(uint16_t)c.p[0].mv; q[4] = (uint8_t)((uint16_t)c.p[0].mv >> 8);
    q[5] = (uint8_t)c.p[1].raw_x16;      q[6] = (uint8_t)(c.p[1].raw_x16 >> 8);
    q[7] = (uint8_t)(uint16_t)c.p[1].mv; q[8] = (uint8_t)((uint16_t)c.p[1].mv >> 8);
    q[9] = (uint8_t)c.deadband_mv;       q[10] = (uint8_t)(c.deadband_mv >> 8);
    q[11] = (uint8_t)c.unix_time;        q[12] = (uint8_t)(c.unix_time >> 8);
    q[13] = (uint8_t)(c.unix_time >> 16); q[14] = (uint8_t)(c.unix_time >> 24);
  }
  current_source_->sendResponse(command_byte, 0, p, sizeof(p));
}

void CommandProcessor::serviceClosedLoop() {
  if (frame_count_ == 0) return;
  uint32_t dt_us;
  float v_raw;
  if (AinSampler::running()) {
    // The background sampler owns the ADC whenever it runs (whichever channels
    // are active), so the loop must not convert for itself. It takes every
    // second 1 kHz sample of Analog In 1: 500 Hz on the sampler's clock. The
    // step length is the time between the two samples used, so a late main
    // loop or a dropped sample changes the step, not the integral.
    AinSampler::Latest latest;
    if (!AinSampler::latest(latest)) return;
    if (!ain_loop_synced_ || latest.seq < ain_loop_seq_) {   // trial start, or the sampler restarted
      ain_loop_seq_ = latest.seq;
      ain_loop_t_us_ = latest.t_us;
      ain_loop_synced_ = true;
      return;
    }
    if (latest.seq - ain_loop_seq_ < mode4_sampler_decimation) return;
    ain_loop_seq_ = latest.seq;
    dt_us = latest.t_us - ain_loop_t_us_;
    ain_loop_t_us_ = latest.t_us;
    // The single conversions, not the sampler's filtered values: the smoother
    // below is the loop's own, so a single-input loop behaves the same with
    // or without the sampler. Each input is converted to volts with its own
    // calibration before the two are subtracted. Analog In 2 is taken 0.5 ms
    // after Analog In 1 here (about 40 us without the sampler), so a fast
    // signal common to both inputs does not cancel completely
    // (docs/analog-in-sampling.md). Metronome builds: each value is the mean
    // of one millisecond's conversions, the two inputs converted at the
    // same moments (one on each converter).
    v_raw = ainMv(1, (int)latest.raw[0]) / 1000.0f;
    if (loop_input_ == mode4_input_ain1_minus_ain2) v_raw -= ainMv(2, (int)latest.raw[1]) / 1000.0f;
  } else {
    // No background sampler: convert here, paced by the main loop.
    uint32_t sample_period_us = microseconds_per_second / mode4_sample_rate_hz;
    uint32_t now = micros();
    if ((now - last_sample_us_) < sample_period_us) return;
    dt_us = now - last_sample_us_;
    last_sample_us_ = now;
    v_raw = ainMv(1, analogRead(mode4_ain_pin)) / 1000.0f;  // calibrated when a record exists
    if (loop_input_ == mode4_input_ain1_minus_ain2) v_raw -= ainMv(2, analogRead(ain2_pin)) / 1000.0f;
  }
  // Smoothed with the G3-style EWMA so one noisy conversion cannot step a
  // frame (time constant about 3.9 ms at alpha 0.4 and 500 Hz). The first
  // sample after trial start seeds the filter. The calibrated line
  // extrapolates: keep the loop input finite and inside the front-end's
  // range, or one bad conversion/record would poison the EWMA state for the
  // rest of the trial (frame_accum_ is guarded below; the filter is not
  // otherwise).
  if (!isfinite(v_raw)) v_raw = 0.0f;
  // A difference of two ±10 V inputs spans ±20 V.
  const float v_limit = (loop_input_ == mode4_input_ain1_minus_ain2) ? 2.0f * mode4_ain_input_range_volts
                                                                      : mode4_ain_input_range_volts;
  v_raw = fmaxf(-v_limit, fminf(v_limit, v_raw));
  if (!ain_filter_primed_) {
    ain_filtered_v_ = v_raw;
    ain_filter_primed_ = true;
  } else {
    ain_filtered_v_ += mode4_ain_filter_alpha * (v_raw - ain_filtered_v_);
  }
  // Deadband (F2): a static input a few mV off the calibrated zero must not
  // creep the pattern — |v| below the channel's deadband counts as 0 fps.
  // Analog In 1's deadband is used for either loop input (for the difference
  // it is the band around "the two inputs are equal").
  float v_eff = (fabsf(ain_filtered_v_) * 1000.0f < (float)ain_cal_.ch[0].deadband_mv)
                    ? 0.0f
                    : ain_filtered_v_;
  // gain is in tenths of fps per volt: fps = V * gain / 10 (constants.h § Mode 4).
  float fps = v_eff * ((float)gain_ / mode4_gain_counts_per_fps_per_volt);
  frame_accum_ += fps * ((float)dt_us / (float)microseconds_per_second);

  bool changed = false;
  // Frame skipping in O(1): the accumulator holds fractional frames of motion
  // since the last displayed frame. Take the whole part as ONE modular step and
  // load the resulting frame once — intermediate indices were never displayed.
  // (The previous one-per-iteration while loops reached the same index after N
  // iterations; with unity gain now 100 fps/V a stalled loop could make N large,
  // and a non-finite accumulator would never have terminated.) Bounded to one
  // pass around the pattern per tick.
  if (!isfinite(frame_accum_)) frame_accum_ = 0.0f;
  float whole = truncf(frame_accum_);
  if (whole != 0.0f) {
    frame_accum_ -= whole;
    const int32_t n = (int32_t)frame_count_;
    int32_t steps = (whole > 65535.0f) ? 65535 : (whole < -65535.0f) ? -65535 : (int32_t)whole;
    steps %= n;                                   // -n < steps < n
    cur_frame_index_ = (uint16_t)(((int32_t)cur_frame_index_ + steps + n) % n);
    changed = true;
  }
  if (changed) loadFrame(cur_frame_index_);
}

// STATE(sd_reads): how many readFrame calls the pattern being closed / left
// received — the host cannot derive it from FRAME records (replaced-before-
// transfer frames are not FRAMEs) nor, since same-index 0x70s skip the read,
// from accepted commands. Emitted from enterAllOff and enterPatternMode; the
// counter restarts at 0 so a STOP followed by a new trial emits it once.
static constexpr uint32_t kSdReadsCheckpoint = 30000;  // ≈ 2.5 min at 200 reads/s

void CommandProcessor::flushOpenReads() {
  if (open_reads_ == 0) return;
  // code = binary shift, arg = reads >> shift: a 20-minute single-pattern trial at
  // 300 reads/s is 360k reads, well past a bare u16 (Codex review).
  uint8_t shift = 0;
  uint32_t v = open_reads_;
  while (v > 0xFFFF) { v >>= 1; ++shift; }
  Telemetry::state(Telemetry::ST_SD_READS, shift, (uint16_t)v);
  open_reads_ = 0;
}

// Buffer ownership changes hands (error glyph / all-on / dark / streamed frame /
// PSRAM index block / pattern open): drop the SD-frame validity AND its
// provenance, so a FRAME record for the new content never inherits sd_read /
// contiguous flags or a stale request time, and count an SD frame that never
// reached the panels as superseded (Codex review, 2026-09-13).
// The pixels stay, the derived outputs (DAC frame marker, LUT) may not: make the
// next SET_FRAME_POSITION for this index run loadFrame again, but keep the
// buffer's provenance and count it as superseded only if it was never shown
// (Codex round 2: an AO change between two loads lost one superseded count).
void CommandProcessor::dropFrameCache() {
  // Reuse eligibility only: the pixels stay valid (and may still be presented at the
  // next refresh), so provenance and presentation accounting are untouched — an
  // unpresented frame is counted as superseded when its pixels are actually replaced.
  sd_cache_ok_ = false;
}

void CommandProcessor::invalidateFrameBuf() {
  noteBufferReplaced();
#ifdef PERF_ASYNC_FRAME
  ahead_state_ = kAheadNone;   // the frame read ahead belonged to the display that ends here
#endif
  frame_buf_is_frame_ = false;
  sd_cache_ok_ = false;
  frame_src_flags_ = 0;
  frame_req_us_ = micros();
}

// Why a pattern did not start, for the reply of the command that asked for it.
// The text begins "<command>: load failed" for every cause (hosts match on
// that); a pattern of the wrong size also names both sizes.
const char *CommandProcessor::loadFailedText(const char *command) {
  static char text[176];
  const uint8_t r = sd_.lastHeaderRows(), c = sd_.lastHeaderCols();
  const bool size = PatternFit::fit(r, c, ArenaRows::rows(), panel_count_per_frame_col) == PatternFit::kRefused ||
                    (uint16_t)r * c > arena_panel_count_max;
  if (last_load_error_ == CE_ARENA_MISMATCH && !size) {
    // The other cause of this code: more panels in the header's mask than in its grid.
    snprintf(text, sizeof(text), "%s: load failed: the panel mask in the pattern header names more panels than %u x %u",
             command, (unsigned)r, (unsigned)c);
  } else if (last_load_error_ == CE_ARENA_MISMATCH) {
    snprintf(text, sizeof(text),
             "%s: load failed: the pattern is %u x %u panels, the controller drives %u x %u "
             "(it plays the same columns with as many rows or more, up to %u panels)",
             command, (unsigned)r, (unsigned)c,
             (unsigned)ArenaRows::rows(), (unsigned)panel_count_per_frame_col,
             (unsigned)arena_panel_count_max);
  } else {
    snprintf(text, sizeof(text), "%s: load failed", command);
  }
  return text;
}

uint8_t CommandProcessor::readFrameCounted(uint16_t frame_index, uint8_t *dest, size_t dest_cap, uint32_t &t_sd, bool ahead) {
  // Health (#50): breadcrumb + readFrame timing. Only caller of readFrame.
  Health::mark(Health::OP_SD_READ);
  t_sd = micros();
  uint8_t err = sd_.readFrame(frame_index, dest, dest_cap);
  t_sd = micros() - t_sd;
  Health::clear();
  ++Health::stats.sd_reads;
  ++open_reads_;
  if ((open_reads_ % kSdReadsCheckpoint) == 0) {
    // Cumulative checkpoint (STATE kind 14, own kind so kind 13 keeps its meaning): a
    // watchdog reset mid-trial would otherwise lose the read count of exactly the
    // trial worth analysing (Codex rounds 2/3).
    uint8_t shift = 0;
    uint32_t v = open_reads_;
    while (v > 0xFFFF) { v >>= 1; ++shift; }
    Telemetry::state(Telemetry::ST_SD_READS_CKPT, shift, (uint16_t)v);  // own kind: kind 13 keeps its meaning
  }
  if (t_sd > Health::stats.sd_read_max_us) Health::stats.sd_read_max_us = t_sd;
  // A read ahead that failed is recorded whatever it took: the step reads the
  // frame again, and when that works nothing else would show the failure.
  if (t_sd > Telemetry::kSdSlowThresholdUs || (ahead && err != CE_NONE)) {
    // Attribute the stall to the slowest phase of the read (seek = FAT walk /
    // O(1); body = data sectors incl. the CMD18 restart; tail = CRC trailer),
    // then the card's error context: did SdFat see an error / retry, or did
    // the card simply hold the bus (housekeeping)?
    uint32_t hundreds = t_sd / 100;
    uint32_t s = sd_.lastSeekUs(), b = sd_.lastBodyUs(), c = sd_.lastTailUs();
    uint8_t phase = (s >= b && s >= c) ? Telemetry::kSdSlowPhaseSeek
                  : (b >= c)           ? Telemetry::kSdSlowPhaseBody
                                       : Telemetry::kSdSlowPhaseTail;
    if (err != CE_NONE) phase |= Telemetry::kSdSlowErrorFlag;
    Telemetry::state(Telemetry::ST_SD_SLOW, phase, hundreds > 0xFFFF ? 0xFFFF : (uint16_t)hundreds);
    // errorData() is the USDHC IRQSTAT the driver saved at its LAST error (sticky, may
    // predate this read); its informative bits are 16-28 (command/data timeout, CRC,
    // end-bit, auto-CMD12, DMA errors) — keep the upper half (Codex review).
    Telemetry::state(Telemetry::ST_SD_SLOW_CTX, sd_.cardErrorCode(),
                     (uint16_t)(sd_.cardErrorData() >> 16));
  }
  return err;
}

bool CommandProcessor::loadFrame(uint16_t frame_index, bool playback_step) {
  // Request/decision time of the frame about to be loaded: the 0x70 dispatch
  // when handleSetFramePosition asked for it, else now (Mode 2/4 decided here).
  noteBufferReplaced();  // counts the previous SD frame when it never reached the panels
  frame_req_us_ = pending_req_valid_ ? pending_req_us_ : micros();
  pending_req_valid_ = false;
  frame_buf_is_frame_ = false;  // being overwritten; set again below on success
  frame_src_flags_ = 0;
  uint32_t t_sd = 0;
  uint8_t err = CE_NONE;
#ifdef PERF_ASYNC_FRAME
  // Open-loop playback read this frame ahead of time (readAhead): the same
  // bytes of the same open file, without the card in the time between the
  // playback clock and the frame boundary. Taken by that playback's own step
  // only, and only while the file and the pattern list are what they were.
  const uint32_t ahead_bytes = (uint32_t)stream_frame_prefix_byte_count
                               + (uint32_t)sd_.info().sent_panels * sd_.info().block_size;
  const bool ahead = playback_step && ahead_state_ == kAheadReady && ahead_index_ == frame_index &&
                     sd_.patternOpen() && ahead_serial_ == sd_.openSerial() &&
                     ahead_generation_ == sd_.generation() && ahead_bytes <= sizeof(frame_buf_);
  ahead_state_ = kAheadNone;
  if (ahead) {
    t_sd = ahead_sd_us_;
    memcpy(frame_buf_, ahead_buf_, ahead_bytes);
  } else
#endif
  {
    err = readFrameCounted(frame_index, frame_buf_, sizeof(frame_buf_), t_sd);
  }
  Health::stats.last_sd_read_us = t_sd;  // the read that produced this frame -> telemetry FRAME.sd_load_us
  last_load_error_ = err;
  if (err != CE_NONE) {
    DBG_PRINTF("[cmd] loadFrame %u failed err=%u\n",
               (unsigned)frame_index, (unsigned)err);
    showError(err);
    return false;
  }
  // The frame just read has the open pattern's block size, whatever was in
  // the buffer before (a dark frame, a PSRAM frame or an error glyph after a
  // stop leave their own): the patches and the range check below, and the
  // send, must use the pattern's.
  block_byte_count_ = sd_.info().block_size;
  // The panels the controller drives: a file with more rows has more blocks
  // per frame, which readFrame() checked and did not keep (PatternFit.h).
  frame_byte_count_ = (uint16_t)(stream_frame_prefix_byte_count
                                 + (uint32_t)sd_.info().sent_panels * block_byte_count_);
  patchDispMode();
  patchTrialRange();
  // A range byte above the largest range is never sent. Without a per-trial
  // range the bytes are the file's own: one above the limit means the file
  // was written for the retired duty byte (2026-12-21 default: rejected).
  if (frameHasBadRange()) {
    DBG_PRINTF("[cmd] loadFrame %u: range byte above %u (old pattern file)\n",
               (unsigned)frame_index, (unsigned)G6::range_max);
    last_load_error_ = CE_OLD_PATTERN;
    showError(CE_OLD_PATTERN);
    return false;
  }
  frame_buf_is_frame_ = true;
  frame_src_flags_ = (uint8_t)(Telemetry::kFrameFlagSdRead
                               | (sd_.contiguous() ? Telemetry::kFrameFlagContiguous : 0));
#ifdef PERF_ASYNC_FRAME
  if (ahead) frame_src_flags_ |= Telemetry::kFrameFlagReadAhead;
#endif
  bool outputs_ok = true;
  if (ao_mode_ == 1) {
    // frame_number AO (#135): DAC tracks the frame position, 0 V = frame 0 ..
    // 5 V = last frame. loadFrame only runs when the index CHANGES, so the
    // ~100 µs blocking I2C write costs nothing while a frame is held.
    outputs_ok = writeDacMv(frame_count_ > 1
                                ? (uint16_t)((uint32_t)frame_index * 5000 / (frame_count_ - 1))
                                : (uint16_t)0);
  } else if (ao_lut_len_ > 0 && ao_lut_mode_ == 0) {
    ao_lut_idx_ = (uint16_t)(frame_index % ao_lut_len_);
    outputs_ok = applyAoLut(ao_lut_idx_);
  }
  // The same-index skip may reuse this frame only if its derived outputs were
  // actually applied: after an I²C failure the next 0x70 for the same index must
  // come back through here and retry (whole-stack review, 2026-09-13).
  sd_cache_ok_ = outputs_ok;
  return true;
}

// ---------------------------------------------------------------------------
// State transitions
// ---------------------------------------------------------------------------

// What a trial (0x08) owns: its end time (Duration) and its per-trial range.
// Both end with the trial. Every display entry that is not that trial calls
// this (all-off and Stop, all-on, a streamed frame, a PSRAM frame, the error
// glyph): before, a trial stopped early left its deadline armed, and a display
// started afterwards went dark when that old deadline passed; and a trial
// replaced by all-on kept its range for a later 0x70 on the open pattern.
// 0x70 while a trial runs is part of that trial, whatever its mode (a Mode 2
// or 4 trial goes on as SHOW_FRAME): the end time and the range stay.
void CommandProcessor::endTrial() {
  trial_end_ms_ = 0;
  trial_range_param_ = G6::trial_range_stored;
}

void CommandProcessor::enterAllOff() {
  endTrial();
  Health::mark(Health::OP_CMD_DISARM, 0);  // the STOP-path PIT access (IntervalTimer::end)
#ifdef PERF_ASYNC_FRAME
  // No further frame starts and the one in flight is finished at once (one
  // pair per tick); returns when it has ended.
  spi_.abortFrame();
  noteSendStopped();
#else
  spi_.disarmRefreshTimer();
#endif
  Health::clear();
  // Panels run in Persistent mode and HOLD their last received frame, so simply
  // stopping transmission leaves them lit. Push an all-dark frame so they
  // actually blank, then go quiet. Sent a few times for reliability on the
  // shared (wired-OR CIPO) bus; one dropped frame would otherwise stay lit.
  fillFrameBufferDark();
  spi_.waitFrameDone();  // the 2 ms below count from the end of a frame still on the wire
  for (uint8_t i = 0; i < 3; ++i) {
    // Back-to-back frames reached a panel still busy with the previous one, which
    // armed its receive late and dropped the first bytes (PE03 -> 3 s lockout).
    // The wait comes before the FIRST dark frame too: the frame that was on
    // display may have gone out a moment ago, and a frame of 5-byte PSRAM
    // blocks is short (under 100 us for 10 panel sets without the short-block
    // chip-select hold), so without it the first panel sets got the dark
    // block while still handling their last block and dropped it (one missing
    // and one stale reply per panel at stop, bench 2026-12-13).
    delayMicroseconds(2000);
    spi_.transferFrame(frame_buf_, block_byte_count_);
  }
  state_ = ArenaState::ALL_OFF;
  frame_byte_count_ = 0;
  Telemetry::state(Telemetry::ST_STATE_CHANGE, (uint8_t)ArenaState::ALL_OFF, pattern_id_);
  flushOpenReads();
}

// Stop (STOP_DISPLAY 0x30): every output the controller drives goes off.
//   Analog Out          stop_analog_out_mv (0 V), a running table (0xA2) ends; the mode (0xA3) stays
//   Digital IO 1 and 2  LOW where the port is a programmable output
//   Digital IO 3 and 4  LOW, PWM off (the pair stays in output mode)
// Not touched: port roles and directions, devices on the Qwiic jack (the
// controller does not know what they are), the USB-C power contract.
// False when Analog Out could not be written; everything else is still done.
bool CommandProcessor::outputsOff() {
  ao_lut_len_ = 0;
  dropFrameCache();   // outputs derived from the frame changed: the next 0x70 derives them again
  // Always written. A failed write is an error when the DAC answered at boot
  // or took a write since (it may hold a level); a board on which it never
  // answered has no Analog Out to turn off.
  bool ok = writeDacMv(stop_analog_out_mv);   // the level is one constant (constants.h), 0 V by decision
  if (!ok && !(ao_boot_status_ & ao_boot_dac_answered) && !ao_written_) ok = true;
  for (uint8_t port = 1; port <= 2; ++port) {
    if (dio_role_[port - 1] == DioRole::kOutProgrammable) {
      digitalWrite(port == 1 ? do1_data_pin : do2_data_pin, LOW);
    }
  }
  DioPair::outputsOff();
  return ok;
}

// False: the refresh could not start (the display is dark, ALL_OFF).
bool CommandProcessor::enterAllOn() {
  endTrial();                    // this display is not that trial
  spi_.disarmRefreshTimer();
  noteSendStopped();
  block_byte_count_ = G6::block_byte_count_gs16;
  // All-on is sent like any frame: in the selected mode (its display mode
  // and refresh rate), at the all-on range.
  if (!refresh_rate_explicit_) refresh_rate_hz_ = defaultRefreshFor(block_byte_count_);
  fillFrameBufferAllOn(block_byte_count_);
  state_ = ArenaState::ALL_ON;
  if (!spi_.armRefreshTimer(refresh_rate_hz_)) {
    enterAllOff();
    return false;
  }
  Telemetry::state(Telemetry::ST_STATE_CHANGE, (uint8_t)ArenaState::ALL_ON, 0);
#ifdef DEBUG_SERIAL
  DBG_PRINTF("[cmd] enterAllOn block=%u refresh=%lu Hz frame_bytes=%u\n",
             (unsigned)block_byte_count_,
             (unsigned long)refresh_rate_hz_,
             (unsigned)frame_byte_count_);
  const uint8_t *p = frame_buf_ + AC::constants::stream_frame_prefix_byte_count;
  DBG_PRINTF("[cmd] first_block: %02X %02X %02X %02X %02X %02X %02X %02X\n",
             p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7]);
#endif
  return true;
}

// False: the refresh could not start (the display is dark, ALL_OFF).
bool CommandProcessor::enterStreamingFrame(uint16_t block_byte_count) {
  endTrial();                    // this display is not that trial
  spi_.disarmRefreshTimer();
  noteSendStopped();
  block_byte_count_ = block_byte_count;
  state_ = ArenaState::STREAMING_FRAME;
  if (!spi_.armRefreshTimer(refresh_rate_hz_)) {
    enterAllOff();
    return false;
  }
  Telemetry::state(Telemetry::ST_STATE_CHANGE, (uint8_t)ArenaState::STREAMING_FRAME, 0);
  return true;
}

bool CommandProcessor::enterPatternMode(ArenaState mode, uint16_t pattern_id,
                                        int16_t frame_rate_hz, int16_t gain,
                                        uint16_t init_frame, uint16_t duration_ticks) {
  spi_.disarmRefreshTimer();
  noteSendStopped();
  flushOpenReads();              // STATE(sd_reads) for the pattern being left, if any
  invalidateFrameBuf();          // a new pattern: whatever is buffered is not its frame

  Health::mark(Health::OP_SD_OPEN);  // #50 breadcrumb: SD open + header validate
  uint8_t err = sd_.openPattern(pattern_id);
  last_load_error_ = err;   // loadFrame() below sets it again; a failed open must not leave an older code
  Health::clear();
  Telemetry::state(Telemetry::ST_SD_OPEN, err, pattern_id);  // success and failure alike
  if (err != CE_NONE) {
    DBG_PRINTF("[cmd] openPattern %u failed err=%u\n",
               (unsigned)pattern_id, (unsigned)err);
    showError(err);
    return false;
  }
  // Layout of the file we will random-access: contiguous (O(1) seeks) or not,
  // volume type, cluster size — the context for every sd_load_us in this trial.
  {
    uint32_t spc = sd_.sectorsPerCluster();
    Telemetry::state(Telemetry::ST_SD_LAYOUT,
                     (uint8_t)((sd_.contiguous() ? 1 : 0) | (sd_.fatType() == 64 ? 2 : 0)
                               | (sd_.appliedLegacySeek() ? 4 : 0) | (sd_skip_same_index_ ? 0 : 8)
                               | (sd_.info().num_panels > sd_.info().sent_panels ? 16 : 0)),
                     spc > 0xFFFF ? 0xFFFF : (uint16_t)spc);
  }

  pattern_id_      = pattern_id;
  frame_count_     = sd_.info().frame_count;
  block_byte_count_ = sd_.info().block_size;
  frame_rate_hz_   = frame_rate_hz;
  gain_            = gain;
  cur_frame_index_ = (frame_count_ > 0) ? (uint16_t)(init_frame % frame_count_) : 0;
  frame_accum_     = 0.0f;
  ain_filter_primed_ = false;  // Mode 4: re-seed the input smoother per trial
  ain_loop_synced_ = false;    // Mode 4 with the background sampler: start counting samples from now

  if (!loadFrame(cur_frame_index_)) return false;  // showError already raised

  if (!refresh_rate_explicit_) refresh_rate_hz_ = defaultRefreshFor(block_byte_count_);

  uint32_t now = micros();
  last_advance_us_ = now;
  playback_rebase_ = true;   // metronome builds: set again when the first frame goes out (handlePresented)
  last_sample_us_  = now;
  trial_end_ms_ = duration_ticks
      ? millis() + (uint32_t)duration_ticks * AC::constants::duration_tick_ms
      : 0;
  // 0 means "not armed": a deadline that lands on 0 (once in 49.7 days of uptime) ends 1 ms late.
  if (duration_ticks && trial_end_ms_ == 0) trial_end_ms_ = 1;
  trial_end_us_ = now + (uint32_t)duration_ticks * AC::constants::duration_tick_ms * 1000u;
  state_ = mode;
  if (!spi_.armRefreshTimer(refresh_rate_hz_)) {
    // No refresh timer → nothing would ever reach the panels. Park in ALL_OFF
    // and fail the trial start (TRIAL_PARAMS replies "load failed") instead of
    // acknowledging a display state that cannot display (Codex E8).
    enterAllOff();
    return false;
  }
  Telemetry::state(Telemetry::ST_STATE_CHANGE, (uint8_t)mode, pattern_id_);
  tel_last_frame_ = tel_last_pattern_ = 0xFFFF;  // first refresh of the trial records a FRAME
  DBG_PRINTF("[cmd] enterPatternMode state=%u id=%u frames=%u rate=%u gain=%d\n",
             (unsigned)mode, (unsigned)pattern_id_, (unsigned)frame_count_,
             (unsigned)frame_rate_hz_, (int)gain_);
  return true;
}

void CommandProcessor::showError(uint8_t code) {
#ifdef PERF_ASYNC_FRAME
  // A mode with dark_on_error (2P imaging): no glyph light on the sample. The
  // error is still in the command's reply and in telemetry (arg 1 = the
  // display went dark and no glyph was shown).
  if (OpMode::table[op_mode_].dark_on_error) {
    Telemetry::state(Telemetry::ST_ERROR_GLYPH, code, 1);
    enterAllOff();
    DBG_PRINTF("[cmd] showError code=%u: dark (operating mode %u)\n", (unsigned)code, (unsigned)op_mode_);
    return;
  }
#endif
  endTrial();                    // the glyph has its own hold time; an old trial end must not cut it short
  spi_.disarmRefreshTimer();
  noteSendStopped();
  block_byte_count_ = G6::block_byte_count_gs16;
  invalidateFrameBuf();
  frame_byte_count_ = G6Error::buildErrorFrame(frame_buf_, code, ArenaRows::panels());
  state_ = ArenaState::ERROR_DISPLAY;
  error_until_ms_ = millis() + error_display_hold_ms;
  Telemetry::state(Telemetry::ST_ERROR_GLYPH, code, 0);  // implies state_change -> ERROR_DISPLAY
  uint32_t r = refresh_rate_explicit_ ? refresh_rate_hz_
                                      : defaultRefreshFor(block_byte_count_);
  if (!spi_.armRefreshTimer(r)) {
    // The glyph cannot be sent: dark. The error is in the command's reply and
    // in telemetry (the glyph record above, then timer_fail).
    enterAllOff();
    return;
  }
  DBG_PRINTF("[cmd] showError code=%u hold=%lu ms\n",
             (unsigned)code, (unsigned long)error_display_hold_ms);
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

uint8_t CommandProcessor::dispOpcodeFor(bool gs16) const {
  uint8_t base = gs16 ? G6::cmd_disp_16lvl_oneshot : G6::cmd_disp_2lvl_oneshot;
  return G6::disp_opcode_with_mode(base, panel_disp_mode_);
}

void CommandProcessor::patchDispMode() {
  if (block_byte_count_ == 0 || frame_byte_count_ <= stream_frame_prefix_byte_count) return;
  uint8_t *base = frame_buf_ + stream_frame_prefix_byte_count;
  uint16_t count = (uint16_t)((frame_byte_count_ - stream_frame_prefix_byte_count)
                               / block_byte_count_);
  for (uint16_t p = 0; p < count; ++p) {
    uint8_t *block = base + (uint32_t)p * block_byte_count_;
    // Preserve the opcode family (high 6 bits — GS2 0x1x / GS16 0x3x / PSRAM
    // 0x5x / 0x6x); rewrite only the mode in the low 2 bits. Works for any
    // display block without assuming the grayscale level from block size.
    block[1] = G6::disp_opcode_with_mode((uint8_t)(block[1] & 0xFC), panel_disp_mode_);
    G6::stamp_header_parity(block, block_byte_count_);
  }
  frame_dirty_ = true;   // content changed in place: hand it over again
}

void CommandProcessor::patchTrialRange() {
  if (!G6::trial_range_param_overrides(trial_range_param_)) return;  // the pattern's stored byte flows through
  const uint8_t range = G6::trial_range_from_param(trial_range_param_);
  // v1 display blocks only — the range is each block's last byte. Only
  // the loadFrame() path (Modes 2/3/4) reaches here, so blanking frames, the
  // error glyph, streamed frames, and V2 PSRAM blocks are never touched.
  if (block_byte_count_ != G6::block_byte_count_gs2 &&
      block_byte_count_ != G6::block_byte_count_gs16) return;
  if (frame_byte_count_ <= stream_frame_prefix_byte_count) return;
  uint8_t *base = frame_buf_ + stream_frame_prefix_byte_count;
  uint16_t count = (uint16_t)((frame_byte_count_ - stream_frame_prefix_byte_count)
                               / block_byte_count_);
  for (uint16_t p = 0; p < count; ++p) {
    uint8_t *block = base + (uint32_t)p * block_byte_count_;
    block[block_byte_count_ - 1] = range;
    G6::stamp_header_parity(block, block_byte_count_);
  }
  frame_dirty_ = true;
}

// True when a v1 display block in frame_buf_ has a range byte above the
// largest range. The one check behind "a larger value is never sent" for SD
// frames and streamed frames.
bool CommandProcessor::frameHasBadRange() const {
  if (block_byte_count_ != G6::block_byte_count_gs2 &&
      block_byte_count_ != G6::block_byte_count_gs16) return false;
  if (frame_byte_count_ <= stream_frame_prefix_byte_count) return false;
  const uint16_t count = (uint16_t)((frame_byte_count_ - stream_frame_prefix_byte_count)
                                    / block_byte_count_);
  return G6::first_block_with_bad_range(frame_buf_ + stream_frame_prefix_byte_count,
                                        count, block_byte_count_) >= 0;
}

// Analog Out boot state: 0 V. Called from setup() BEFORE the startup blink.
// Two cases this covers:
//   - Power-on: the MCP4725 loads its DAC register from its own EEPROM, and the
//     part ships with that EEPROM at mid-scale, so an untouched board puts
//     2.5 V on the "Analog Out" BNC until the first SET_AO_VOLTAGE (measured
//     on arena_10-14, 2026-12-10).
//   - Warm reset (SYSTEM_RESET, watchdog): the DAC stays powered and keeps the
//     last commanded level; without an early write it would hold that level
//     through the ~2.5 s startup blink.
// Steps:
//   1. Every boot: set the DAC register to 0 (volatile, ~100 us) and read it
//      back; up to mcp4725_boot_zero_attempts tries.
//   2. If the EEPROM holds anything other than "code 0, normal mode": store
//      that, wait for the write to finish (RDY, at most
//      mcp4725_eeprom_write_timeout_ms) and read it back. A board therefore
//      pays one EEPROM cycle and ~50 ms once in its life; a board whose write
//      fails retries on the next boot. Policy: the firmware owns this default
//      on every arena board; nothing else is ever stored there.
// A board with no DAC answering is left alone (the AO commands report the I2C
// error as before). Cold power-up before the firmware runs is only covered
// once step 2 has succeeded.
//
// MCP4725 read (5 bytes): [RDY POR x x x PD1 PD0 x] [D11..D4] [D3..D0 xxxx]
//                         [x PD1 PD0 x D11..D8] [D7..D0]   <- last two = EEPROM
bool CommandProcessor::readDac(uint8_t r[5]) {
  uint8_t n = Wire.requestFrom((uint8_t)mcp4725_i2c_addr, (uint8_t)5);
  for (uint8_t i = 0; i < 5; ++i) r[i] = (i < n) ? Wire.read() : 0;
  while (Wire.available()) Wire.read();
  return n == 5;
}

void CommandProcessor::initAnalogOut() {
  Wire.begin();
  Wire.setClock(400000);

  // Step 1, verified: write 0 and read the live register back. Retry a few
  // times, because one failed write would otherwise leave the old level on the
  // BNC (the DAC also ignores writes while a previous EEPROM write is busy).
  auto liveIsZero = [](const uint8_t *b) {
    return ((b[0] & 0x06) == 0) && (b[1] == 0) && ((b[2] & 0xF0) == 0);
  };
  uint8_t r[5];
  ao_boot_status_ = ao_boot_ran;
  bool answered = false, zeroed = false;
  for (uint8_t attempt = 0; attempt < mcp4725_boot_zero_attempts && !zeroed; ++attempt) {
    if (attempt) delay(2);
    bool wrote = writeDacMv(0);
    uint8_t t[5];
    if (!readDac(t)) continue;   // keep the last complete read in r
    memcpy(r, t, sizeof(t));
    answered = true;
    zeroed = wrote && liveIsZero(r);
  }
  if (!answered) {
    DBG_PRINTF("[dac] boot: no MCP4725 at 0x%02X\n", (unsigned)mcp4725_i2c_addr);
    return;
  }
  ao_boot_status_ |= ao_boot_dac_answered;
  if (zeroed) ao_boot_status_ |= ao_boot_live_zero_verified;
  else DBG_PRINTF("[dac] boot: live register NOT verified at 0 V\n");

  auto eepromIsZero = [](const uint8_t *b) { return ((b[3] & 0x6F) == 0) && (b[4] == 0); };
  if (eepromIsZero(r)) {
    ao_boot_status_ |= ao_boot_eeprom_was_zero;
    return;
  }
  ao_boot_status_ |= ao_boot_eeprom_write_tried;

  const unsigned old_code = (unsigned)(((uint16_t)(r[3] & 0x0F) << 8) | r[4]);
  const unsigned old_pd   = (unsigned)((r[3] >> 5) & 0x03);
  Wire.beginTransmission(mcp4725_i2c_addr);
  Wire.write(mcp4725_cmd_write_dac_eeprom);  // PD = normal
  Wire.write((uint8_t)0x00);                 // D11..D4
  Wire.write((uint8_t)0x00);                 // D3..D0
  uint8_t err = Wire.endTransmission();
  bool stored = false;
  if (err == 0) {
    ao_mv_ = 0;
    uint32_t t0 = millis();
    while ((uint32_t)(millis() - t0) < mcp4725_eeprom_write_timeout_ms) {
      delay(5);
      if (readDac(r) && (r[0] & 0x80)) {  // RDY: EEPROM write finished
        stored = eepromIsZero(r);
        break;
      }
    }
  }
  DBG_PRINTF("[dac] boot: EEPROM default was code %u pd %u; store 0 V %s (i2c err %u)\n",
             old_code, old_pd, stored ? "verified" : "NOT verified", (unsigned)err);
  (void)old_code; (void)old_pd;
  if (stored) ao_boot_status_ |= ao_boot_eeprom_write_verified;
}

// Write a 0-5000 mV level to the MCP4725 (fast-mode 2-byte write). Shared by
// SET_AO_VOLTAGE, LUT playback, and the frame_number AO mode. Blocking I2C at
// 400 kHz ≈ 100 µs — called from setup() and the main loop, never an ISR.
bool CommandProcessor::writeDacMv(uint16_t mv) {
  uint16_t dac_code = (uint16_t)((uint32_t)mv * 4095 / 5000);
  Wire.beginTransmission(mcp4725_i2c_addr);
  Wire.write((uint8_t)((dac_code >> 8) & 0x0F));
  Wire.write((uint8_t)(dac_code & 0xFF));
  uint8_t err = Wire.endTransmission();
  if (err != 0) {
    DBG_PRINTF("[dac] I2C error %u writing mv=%u\n", (unsigned)err, (unsigned)mv);
    return false;
  }
  ao_mv_ = mv;
  ao_written_ = true;
  return true;
}

bool CommandProcessor::applyAoLut(uint16_t idx) {
  if (ao_lut_len_ == 0) return true;
  return writeDacMv(ao_lut_[idx % ao_lut_len_]);
}

// The refresh rate when the host named none (SET_REFRESH_RATE). Metronome
// builds: the selected operating mode's, for every frame type. Blocking
// builds: by grayscale depth, as before.
uint32_t CommandProcessor::defaultRefreshFor(uint16_t block_byte_count) const {
#ifdef PERF_ASYNC_FRAME
  (void)block_byte_count;
  return OpMode::table[op_mode_].refresh_hz;
#else
  return (block_byte_count == G6::block_byte_count_gs2)
             ? refresh_rate_gs2_default
             : refresh_rate_gs16_default;
#endif
}

#ifdef PERF_ASYNC_FRAME
namespace {
inline uint8_t *putU16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); return p + 2; }
inline uint8_t *putU32(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
  return p + 4;
}
}  // namespace

// The three replies below run from flash (FLASHMEM), as do a few other cold
// reply handlers (firmware info, health, SD archive): code in RAM is padded to
// 32 KB steps, and the metronome code took the RAM build over a step, which
// cost 32 KB of stack room. Nothing here is time-critical.
//
// GET_OPERATING_MODE (0x1E) record, also the reply of SET_OPERATING_MODE.
FLASHMEM void CommandProcessor::operatingModeReply(uint8_t command_byte) {
  const OpMode::Row &row = OpMode::table[op_mode_];
  const SpiManager::SpreadStats st = spi_.spreadStats();
  // The frame period in force: the armed one while a display runs, else the
  // one the next display would start with.
  const uint16_t tpf = st.sending && st.ticks_per_frame
      ? st.ticks_per_frame
      : (uint16_t)(refresh_rate_hz_ ? metronome_hz / refresh_rate_hz_ : 0);
  uint8_t r[operating_mode_reply_byte_count];
  uint8_t *p = r;
  *p++ = operating_mode_reply_version;
  *p++ = OpMode::effective(op_mode_, panel_disp_mode_, refresh_rate_hz_);
  *p++ = op_mode_;
  *p++ = panel_disp_mode_;
  p = putU16(p, (uint16_t)refresh_rate_hz_);
  *p++ = row.tick_source;
  *p++ = (uint8_t)((state_ != ArenaState::ALL_OFF ? 0x01 : 0) | (row.dark_on_error ? 0x02 : 0));
  p = putU16(p, (uint16_t)metronome_hz);
  p = putU16(p, tpf);
  *p++ = st.pairs;
  *p++ = all_on_range_;
  *p++ = G6::range_max;
  *p++ = board_id;   // the board this build is for (constants.h); never 0
  current_source_->sendResponse(command_byte, 0, r, sizeof(r));
}

// GET_METRONOME (0x95) record, also the reply of SET_METRONOME.
FLASHMEM void CommandProcessor::metronomeReply(uint8_t command_byte) {
  const Metronome::Stats m = Metronome::stats();
  const SpiManager::SpreadStats st = spi_.spreadStats();
  uint8_t r[metronome_reply_byte_count];
  uint8_t *p = r;
  *p++ = metronome_reply_version;
  *p++ = (uint8_t)((st.sending ? 0x01 : 0) | (Metronome::supplySampled() ? 0x02 : 0) |
                   (Metronome::adcPaused() ? 0x04 : 0));
  p = putU16(p, (uint16_t)metronome_hz);
  p = putU16(p, st.ticks_per_frame);
  *p++ = st.pairs;
  *p++ = (uint8_t)(m.ticks_lost > 0xFF ? 0xFF : m.ticks_lost);
  p = putU32(p, m.ticks);
  p = putU32(p, st.c.frames);
  p = putU32(p, st.c.late_slots);
  p = putU32(p, st.c.skipped_slots);
  p = putU32(p, st.c.skipped_frames);
  p = putU32(p, m.conversions);
  p = putU32(p, m.conv_skipped);
  p = putU32(p, m.conv_missed);
  p = putU32(p, m.samples);
  p = putU32(p, m.samples_held);
  p = putU16(p, m.isr_max_us);
  p = putU16(p, st.last_frame_us);
  current_source_->sendResponse(command_byte, 0, r, sizeof(r));
}

// GET_ANALOG_SAMPLES (0x97): the stored 1 ms samples (Metronome.h), as
// calibrated mV and mA. [06 97 first u32 max u8].
FLASHMEM void CommandProcessor::handleGetAnalogSamples(const uint8_t *args, uint8_t claimed_len) {
  if (claimed_len != 6) {
    current_source_->sendResponse(GET_ANALOG_SAMPLES_CMD, 1, "Expected [06 97 first u32 max u8]");
    return;
  }
  uint32_t first = (uint32_t)args[0] | ((uint32_t)args[1] << 8) | ((uint32_t)args[2] << 16) | ((uint32_t)args[3] << 24);
  uint32_t max = args[4];
  if (max == 0 || max > analog_samples_max_per_reply) max = analog_samples_max_per_reply;
  // first = 0xFFFFFFFF: the latest `max` samples (resolved in readSamples,
  // in the same step that copies them).
  MsAvg::Sample smp[analog_samples_max_per_reply];
  uint32_t next = 0;
  const uint32_t n = Metronome::readSamples(first, max, smp, next);
  const bool supply = PowerInput::compiledIn();
  uint8_t r[analog_samples_header_byte_count + analog_samples_max_per_reply * analog_sample_byte_count];
  // sendResponse drops a payload unless 3 + length < byte_count_per_response_max.
  static_assert(3 + sizeof(r) < byte_count_per_response_max, "a full 0x97 reply must fit one framed reply");
  uint8_t *p = r;
  *p++ = analog_samples_reply_version;
  *p++ = (uint8_t)((ain_cal_.ch[0].valid ? 0x01 : 0) | (ain_cal_.ch[1].valid ? 0x02 : 0) | (supply ? 0x04 : 0));
  p = putU32(p, next);
  p = putU32(p, first);
  *p++ = (uint8_t)n;
  for (uint32_t i = 0; i < n; ++i) {
    for (uint8_t ch = 0; ch < 2; ++ch) {
      float v = ainMvX16((uint8_t)(ch + 1), (float)smp[i].mean_x16[ch]);
      if (v > 32767.0f) v = 32767.0f;
      if (v < -32768.0f) v = -32768.0f;
      p = putU16(p, (uint16_t)(int16_t)lroundf(v));
    }
#ifdef POWER_INPUT_HAS_IMON
    float ma = PowerInput::imonCountsToMa((float)smp[i].mean_x16[MsAvg::kChSupply] / 16.0f);
    if (ma > 65535.0f) ma = 65535.0f;
#else
    const float ma = 0.0f;   // no supply-current input on this board: 0, flagged held
#endif
    p = putU16(p, (uint16_t)lroundf(ma));
    *p++ = smp[i].flags;
  }
  current_source_->sendResponse(GET_ANALOG_SAMPLES_CMD, 0, r, (size_t)(p - r));
}
#endif  // PERF_ASYNC_FRAME

void CommandProcessor::fillFrameBufferAllOn(uint16_t block_byte_count) {
  // Synthesize an all-max-pixel frame using the current panel display mode.
  // Block layout: [header][cmd][200 pixel bytes = 0xFF][range = all_on_range_].
  // Parity is recomputed per block.
  invalidateFrameBuf();
  memset(frame_buf_, 0, sizeof(frame_buf_));

  // Frame prefix: "FR" + frame index 0 — informational only, matches the
  // stream payload layout the SPI dispatcher expects.
  frame_buf_[0] = 'F';
  frame_buf_[1] = 'R';
  frame_buf_[2] = 0;
  frame_buf_[3] = 0;

  uint8_t cmd = dispOpcodeFor(block_byte_count == G6::block_byte_count_gs16);

  for (uint8_t p = 0; p < ArenaRows::panels(); ++p) {
    uint8_t *block = frame_buf_ + stream_frame_prefix_byte_count
                     + (uint32_t)p * block_byte_count;
    block[0] = G6::header_version_v1;  // parity stamped below
    block[1] = cmd;
    // Pixel data = 0xFF, then the range byte.
    for (uint16_t i = 2; i + 1 < block_byte_count; ++i) {
      block[i] = 0xFF;
    }
    block[block_byte_count - 1] = all_on_range_;
    G6::stamp_header_parity(block, block_byte_count);
  }

  frame_byte_count_ = (uint16_t)(stream_frame_prefix_byte_count
                                 + ArenaRows::panels() * block_byte_count);
}

void CommandProcessor::fillFrameBufferDark() {
  // GS2 Persistent frame, all pixels + range byte = 0 → panels scan dark and
  // HOLD dark after transmission stops. A fixed Persistent opcode (not
  // panel_disp_mode_) guarantees blanking even from Triggered/Gated modes,
  // mirroring how the error-glyph path uses a mode-independent opcode.
  invalidateFrameBuf();
  memset(frame_buf_, 0, sizeof(frame_buf_));
  frame_buf_[0] = 'F';
  frame_buf_[1] = 'R';

  const uint16_t blk = G6::block_byte_count_gs2;
  for (uint8_t p = 0; p < ArenaRows::panels(); ++p) {
    uint8_t *block = frame_buf_ + stream_frame_prefix_byte_count
                     + (uint32_t)p * blk;
    block[0] = G6::header_version_v1;          // parity stamped below
    block[1] = G6::cmd_disp_2lvl_persist;      // 0x11 — Persistent, holds dark
    // pixel bytes + range byte remain 0 from the memset above (no lit pixel is dark at any range).
    G6::stamp_header_parity(block, blk);
  }
  block_byte_count_ = blk;
  frame_byte_count_ = (uint16_t)(stream_frame_prefix_byte_count
                                 + ArenaRows::panels() * blk);
}

// ---------------------------------------------------------------------------
// handleBulkWriteCommand — set-pattern-file (0x85)
//
// Returns true only on the one path that hands off to serviceUpload():
// the caller must leave that command unconsumed so parseIncoming() doesn't
// mistake the still-arriving raw bytes for a new command. Every other path
// is rejected, drained, and responded to synchronously right here, so it
// returns false: the caller must consume the command immediately regardless
// of ul_active_'s value for an unrelated transfer on the OTHER source (PR
// #27 review point 1; see the ul_* fields' comment in CommandProcessor.h).
// ---------------------------------------------------------------------------

bool CommandProcessor::handleBulkWriteCommand(const ParsedCommand &cmd) {
  endBlockRead();   // an upload may rewrite the file a 0x8C block read left open
  if (cmd.cmd == SET_FIRMWARE_FILE_CMD) {
    return handleSetFirmwareFile(cmd);
  }
  if (cmd.cmd != SET_PATTERN_FILE_CMD) {
    drainBulkData(cmd.bulk_payload_len);
    current_source_->sendResponse(cmd.cmd, 1, "Unknown bulk command");
    return false;
  }

  // Header: [0x85, idx_lo, idx_hi, len_b0..b7] (already parsed by transport)
  uint16_t idx;
  memcpy(&idx, cmd.data + 1, sizeof(idx));
  uint32_t total_len = cmd.bulk_payload_len;

  // A 0-byte pattern file isn't a valid pattern (no header, no frames);
  // reject it outright rather than opening/keeping an empty file around for
  // something to fail on later (PR #27 review point 7). No drainBulkData()
  // needed: total_len == 0 means no payload bytes follow the header at all.
  if (total_len == 0) {
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, 1, "Empty upload not supported");
    return false;
  }

  if (state_ != ArenaState::ALL_OFF) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, CE_DISPLAY_ACTIVE,
                                  "Stop display before writing to SD");
    return false;
  }

  if (ul_active_) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, 1, "Upload already in progress");
    return false;
  }

  // The write below (SD.remove() + reopen for write) would race whichever
  // OTHER transfer already has this same file open for reading: a
  // download's dl_file_, or, since an archive can be reading any pattern in
  // the library at a given moment, any active archive at all (PR #27 review
  // point 8). Unlike a delete (which only frees clusters a reader degrades
  // gracefully without), a concurrent write reallocates them, so this one
  // is refused outright rather than tolerated.
  if (dl_active_ && dl_idx_ == idx) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, 1, "Pattern is being downloaded");
    return false;
  }

  if (ar_active_) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, 1, "Archive in progress");
    return false;
  }

  if (idx > sd_.patternCount()) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, 1, "Index out of range");
    return false;
  }

  // Build destination path.
  char path[sizeof(ul_path_)];
  if (idx == 0) {
    snprintf(path, sizeof(path), "%s/pattern.temp", AC::constants::pattern_dir);
  } else {
    const char *name = sd_.patternName(idx);
    snprintf(path, sizeof(path), "%s/%s", AC::constants::pattern_dir, name);
  }

  // Recreate /patterns if a prior purge-memory (0x8F) wiped it; cheap and
  // idempotent when the directory already exists (mirrors handleSetFirmwareFile).
  SD.mkdir(AC::constants::pattern_dir);

  // Remove any existing file so we get a clean write. An index that named
  // these bytes names others from here on (0x8C readers compare the generation).
  // Also for idx 0: a pattern can have been renamed to the staging name.
  sd_.bumpGeneration();
  SD.remove(path);
  File f = SD.open(path, FILE_WRITE);
  if (!f) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_PATTERN_FILE_CMD, 1, "SD open failed");
    return false;
  }

  // Hand off to serviceUpload() (driven from loop(), like serviceDownload())
  // to read+write one ~4 KB chunk per loop iteration instead of blocking here
  // for the whole transfer — see the ul_* fields' comment in
  // CommandProcessor.h for why this doesn't desync the command parser.
  snprintf(ul_path_, sizeof(ul_path_), "%s", path);
  ul_file_      = f;
  ul_source_    = current_source_;
  ul_idx_       = idx;
  ul_remaining_ = total_len;
  ul_total_     = total_len;
  ul_start_ms_  = millis();
  ul_deadline_  = millis() + kUploadIdleTimeoutMs;
  ul_phase_     = UploadPhase::kWriting;
  ul_active_    = true;
  return true;
}

// ---------------------------------------------------------------------------
// handleSetFirmwareFile — set-firmware-file (0xE0)
// ---------------------------------------------------------------------------
// Streams the uploaded panel firmware image to /firmware/panel.bin (single
// image, no index) and replies with the uint32 LE CRC-32 of the stored bytes
// so the host can confirm the upload before issuing g6-program-panel.
//
// Still a single blocking call, unlike 0x84/0x85/0x8A, which all stream one
// chunk per loop() call. While this runs, nothing else in loop() executes,
// including serviceDownload()/serviceUpload()/serviceArchive() for an
// unrelated transfer on the OTHER source. That transfer's idle deadline
// measures wall-clock time since its last successfully drained chunk, not
// whether its own host stopped sending, so a long firmware flash here could
// starve it long enough to trip a false timeout and delete its partial
// file (PR #27 review point 1's follow-on hazard, beyond the redispatch bug
// the ownership fix targets). Refusing to start while ANY of
// dl_/ul_/ar_active_ is set avoids that outright, rather than letting this
// run and silently wreck an unrelated transfer's timing. Always returns
// false (no async handoff): every path here, success or failure, is fully
// synchronous by the time it returns.

// FLASHMEM: cold (see the note at handleGetHealth): keeps the RAM1 code below its next 32 KB step.
FLASHMEM bool CommandProcessor::handleSetFirmwareFile(const ParsedCommand &cmd) {
  uint32_t total_len = cmd.bulk_payload_len;

  if (state_ != ArenaState::ALL_OFF) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_FIRMWARE_FILE_CMD, CE_DISPLAY_ACTIVE,
                                  "Stop display before writing to SD");
    return false;
  }

  if (dl_active_ || ul_active_ || ar_active_) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_FIRMWARE_FILE_CMD, 1,
                                  "Bulk transfer already in progress");
    return false;
  }

  SD.mkdir(AC::constants::firmware_dir);
  SD.remove(AC::constants::firmware_path);
  File f = SD.open(AC::constants::firmware_path, FILE_WRITE);
  if (!f) {
    drainBulkData(total_len);
    current_source_->sendResponse(SET_FIRMWARE_FILE_CMD, 1, "SD open failed");
    return false;
  }

  static constexpr size_t CHUNK = 4096;
  static uint8_t chunk[CHUNK];
  uint32_t remaining = total_len;
  uint32_t crc       = 0xFFFFFFFFu;  // CRC-32/ISO-HDLC running state
  uint32_t t_idle    = millis();
  uint32_t t_start   = millis();
  bool ok            = true;
  const char *fail_msg = "Upload timeout";

  while (remaining > 0) {
    Health::watchdogKick();  // synchronous upload (30 s idle deadline) in loop() context
    size_t want = (remaining < CHUNK) ? (size_t)remaining : CHUNK;
    size_t got  = current_source_->readBulkBytes(chunk, want);
    if (got) DioPair::hostActivity();    // bytes from the host: PWM host timeout (DioPair.h)
    if (got > 0) {
      size_t written = f.write(chunk, got);
      if (written != got) {
        fail_msg = "SD write error (card full?)";
        ok = false;
        break;
      }
      crc = G6::crc32_update(crc, chunk, got);
      remaining -= (uint32_t)got;
      t_idle = millis();
    } else {
      if ((uint32_t)(millis() - t_idle) > 30000U) { ok = false; break; }
      yield();
    }
  }

  uint32_t elapsed_ms = millis() - t_start;
  f.close();
  if (!ok) {
    SD.remove(AC::constants::firmware_path);
    // Drain undelivered payload so leftover bytes don't desync the command loop.
    drainBulkData(remaining);
    current_source_->sendResponse(SET_FIRMWARE_FILE_CMD, 1, fail_msg);
    return false;
  }

  crc ^= 0xFFFFFFFFu;  // CRC-32 final XOR
  uint32_t kbps = elapsed_ms > 0 ? (uint32_t)(total_len / elapsed_ms) : 0;
  DBG_PRINTF("[cmd] set-firmware-file wrote %lu bytes in %lu ms (%lu kB/s) crc=0x%08lX\n",
             (unsigned long)total_len, (unsigned long)elapsed_ms,
             (unsigned long)kbps, (unsigned long)crc);
  uint8_t crc_buf[4];
  memcpy(crc_buf, &crc, sizeof(crc));  // uint32 LE
  current_source_->sendResponse(SET_FIRMWARE_FILE_CMD, 0, crc_buf, sizeof(crc_buf));
  return false;
}

// ---------------------------------------------------------------------------
// handleGetFirmwareInfo — get-firmware-info (0xE3)
// ---------------------------------------------------------------------------
// Replies with the 32-byte footer at the end of /firmware/panel.bin:
//   {magic[8], version[16], image_crc32(u32 LE), image_size(u32 LE)}.

FLASHMEM void CommandProcessor::handleGetFirmwareInfo() {
  File f = SD.open(AC::constants::firmware_path, FILE_READ);
  if (!f) {
    current_source_->sendResponse(GET_FIRMWARE_INFO_CMD, 1, "No firmware image present");
    return;
  }
  uint32_t sz = (uint32_t)f.size();
  constexpr uint8_t FOOT = AC::constants::firmware_footer_byte_count;
  if (sz < FOOT) {
    f.close();
    current_source_->sendResponse(GET_FIRMWARE_INFO_CMD, 1, "Firmware image too small");
    return;
  }
  uint8_t footer[FOOT];
  f.seek(sz - FOOT);
  size_t n = f.read(footer, FOOT);
  f.close();
  if (n != (size_t)FOOT) {
    current_source_->sendResponse(GET_FIRMWARE_INFO_CMD, 1, "Footer read failed");
    return;
  }
  current_source_->sendResponse(GET_FIRMWARE_INFO_CMD, 0, footer, FOOT);
}

// ---------------------------------------------------------------------------
// handleProgramPanel — g6-program-panel (0xC8): reflash one panel over SPI ISP
// ---------------------------------------------------------------------------
// [0x02, 0xC8, panel_index]. Caller (the switch) has already required ALL_OFF.
// Blocks for several seconds while the panel stages → commits → reboots.

void CommandProcessor::handleProgramPanel(const ParsedCommand &cmd) {
  if (cmd.data_len < 3) {
    current_source_->sendResponse(G6_PROGRAM_PANEL_CMD, 1, "Expected [02 C8 panel_number]");
    return;
  }
  // Payload is the 1-based panel NUMBER (matches the panel-map labels); the arena
  // config is 0-based (panel_index = row*panel_count_per_frame_col + col), so
  // convert here.
  uint8_t panel_number = cmd.data[2];
  if (panel_number < 1) {
    current_source_->sendResponse(G6_PROGRAM_PANEL_CMD, 1, "panel numbers are 1-based (1..N)");
    return;
  }
  identity_.forget(panel_number, panel_number);   // new firmware: its stored identity is void
  uint8_t panel_index = (uint8_t)(panel_number - 1);
  DBG_PRINTF("[cmd] g6-program-panel panel=%u (idx=%u) — starting ISP\n",
             (unsigned)panel_number, (unsigned)panel_index);
  char msg[160];  // room for a raw-CIPO hex dump on garbled-reply diagnostics
  bool ok = isp_.programPanel(panel_index, msg, sizeof(msg));
  DBG_PRINTF("[cmd] g6-program-panel panel=%u %s: %s\n",
             (unsigned)panel_number, ok ? "OK" : "FAIL", msg);
  current_source_->sendResponse(G6_PROGRAM_PANEL_CMD, ok ? 0 : 1, msg);
}

// ---------------------------------------------------------------------------
// handleVerifyPanel — g6-verify-panel (0xC9): CRC the panel's RUNNING app flash
// against /firmware/panel.bin (ISP_ENTER + ISP_VERIFY_CRC). Confirms an OTA took.
// [0x02, 0xC9, panel_number]. Caller (the switch) has already required ALL_OFF.
// ---------------------------------------------------------------------------
void CommandProcessor::handleVerifyPanel(const ParsedCommand &cmd) {
  if (cmd.data_len < 3) {
    current_source_->sendResponse(G6_VERIFY_PANEL_CMD, 1, "Expected [02 C9 panel_number]");
    return;
  }
  // 1-based panel number (matches the panel-map) → 0-based arena index.
  uint8_t panel_number = cmd.data[2];
  if (panel_number < 1) {
    current_source_->sendResponse(G6_VERIFY_PANEL_CMD, 1, "panel numbers are 1-based (1..N)");
    return;
  }
  uint8_t panel_index = (uint8_t)(panel_number - 1);
  char msg[160];
  bool ok = isp_.verifyPanel(panel_index, msg, sizeof(msg));
  DBG_PRINTF("[cmd] g6-verify-panel panel=%u %s: %s\n",
             (unsigned)panel_number, ok ? "MATCH" : "NOMATCH", msg);
  current_source_->sendResponse(G6_VERIFY_PANEL_CMD, ok ? 0 : 1, msg);
}

// ---------------------------------------------------------------------------
// Panel inventory — per-panel presence + firmware fingerprint, one 32-panel
// page per reply (wire format: PanelInventory.h). 0xD0 rescans (COMM_CHECK /
// ISP traffic on the panel bus, so the same gate as 0xC8/0xC9) and replies
// with page 0; 0xD1 is a pure read.
// ---------------------------------------------------------------------------
FLASHMEM void CommandProcessor::sendInventoryPage(uint8_t echo_cmd, uint8_t first) {
  uint8_t payload[PanelInventory::kPageBytesMax];
  // The boot scan is this class's state, not the inventory's: report it in the
  // flags byte so a host can wait out the scan (and its retry).
  size_t len = inventory_.buildPage(first, payload, /*boot_scan_pending=*/late_boot_blank_pending_);
  current_source_->sendResponse(echo_cmd, 0, payload, len);
}

FLASHMEM void CommandProcessor::handlePanelInventoryScan(uint8_t action) {
  if (action > 2) {
    current_source_->sendResponse(PANEL_INVENTORY_SCAN_CMD, 1,
                                  "action must be 0 presence, 1 presence+fingerprint, 2 presence+identity");
    return;
  }
  if (state_ != ArenaState::ALL_OFF) {
    current_source_->sendResponse(PANEL_INVENTORY_SCAN_CMD, CE_DISPLAY_ACTIVE,
                                  "Stop display before rescanning panels");
    return;
  }
  if (dl_active_ || ul_active_ || ar_active_) {
    current_source_->sendResponse(PANEL_INVENTORY_SCAN_CMD, 1, "SD transfer in progress");
    return;
  }
  inventory_.scanPresence();
  if (action == 1) inventory_.startFingerprints(/*log_when_done=*/false);
  // Action 2: read every answering panel's identity and tables (0xDE), one
  // page per loop pass, after a fingerprint sweep that may still run. Only
  // for panel firmware with the v3 queries: older firmware shows PE04.
  if (action == 2) startIdentitySweep();
  sendInventoryPage(PANEL_INVENTORY_SCAN_CMD, 0);
}

// GET_PANEL_DIAG (0xD6): [02 D6 panel], panel 1-based. Sends the panel
// diagnostics query (G6PanelProtocol.h, header 0x03 opcode 0x02) to that one
// panel and reads its answer in the next transaction.
//   status 0: payload = [panel status, 20 payload bytes] (CRC-8 verified and
//             dropped). The 20 bytes are the panel firmware's record; the
//             controller does not interpret them.
//   status 1: payload = an ASCII reason, then for "no valid reply" a colon and
//             the 24 bytes as read, in hex.
//   status CE_DISPLAY_ACTIVE: the display is running.
// The display must be stopped: between the query and the read nothing else
// may address the panel, or the panel takes that as the read. The background
// fingerprint sweep addresses panels too, so the command waits for it to end.
// Send it only to a panel whose firmware has the query: older panel firmware
// takes the header as a wrong protocol version and shows the PE04 glyph.
// One read, no retry: after "no valid reply" the panel may still wait for its
// read; the host sends STOP_DISPLAY (three dark frames) to bring it back.
// The query arms no confirmation; the reply check does not judge the panel's
// next reply (SpiManager::transferSinglePanel forgets it).
FLASHMEM void CommandProcessor::handleGetPanelDiag(uint8_t panel_number) {
  if (panel_number < 1 || panel_number > ArenaRows::panels()) {
    current_source_->sendResponse(GET_PANEL_DIAG_CMD, 1, "Panel number out of range");
    return;
  }
  if (state_ != ArenaState::ALL_OFF) {
    current_source_->sendResponse(GET_PANEL_DIAG_CMD, CE_DISPLAY_ACTIVE,
                                  "Stop display before querying a panel");
    return;
  }
  if (inventory_.fingerprintActive() || identity_.active()) {
    current_source_->sendResponse(GET_PANEL_DIAG_CMD, 1, "Panel fingerprint or identity sweep in progress");
    return;
  }
  uint8_t reply[G6::panel_diag_reply_byte_count];
  uint8_t raw[G6::panel_diag_read_byte_count];
  const char *err = "";
  if (isp_.readPanelDiag((uint8_t)(panel_number - 1), reply, raw, &err)) {
    current_source_->sendResponse(GET_PANEL_DIAG_CMD, 0, reply, sizeof(reply) - 1);
    return;
  }
  char msg[24 + 2 * sizeof(raw) + 1];
  int n = snprintf(msg, sizeof(msg), "%s:", err);
  for (size_t i = 0; i < sizeof(raw) && n > 0 && (size_t)n + 2 < sizeof(msg); ++i) {
    n += snprintf(msg + n, sizeof(msg) - (size_t)n, "%02x", raw[i]);
  }
  current_source_->sendResponse(GET_PANEL_DIAG_CMD, 1, msg);
}

FLASHMEM bool CommandProcessor::panelQueryAllowed(uint8_t command_byte) {
  if (state_ != ArenaState::ALL_OFF) {
    current_source_->sendResponse(command_byte, CE_DISPLAY_ACTIVE,
                                  "Stop display before addressing a panel");
    return false;
  }
  if (inventory_.fingerprintActive()) {
    current_source_->sendResponse(command_byte, 1, "Panel fingerprint sweep in progress");
    return false;
  }
  if (identity_.active()) {
    current_source_->sendResponse(command_byte, 1, "Panel identity sweep in progress");
    return false;
  }
  return true;
}

// GET_PANEL_BANK_WINDOWS (0xDC): [02 DC panel], panel 1-based. Asks that one
// panel for its scan configuration (panel command 0x06) and reads the answer
// in the next transaction, exactly like GET_PANEL_DIAG (same rules: display
// stopped, one read, only panel firmware that has the command).
//   status 0: payload = [panel status, 20 payload bytes] (CRC-8 verified and
//             dropped): format (1), flags, active mode, 4 x u16 LE active
//             windows in ns, stored mode (0xFF = no stored record), 4 x u16
//             LE stored windows. Flags: bit0 the scan runs the active table,
//             bit1 a stored record exists, bit2 active == stored, bit3 active
//             == build default, bit4 the last store or erase failed.
//   status 1: an ASCII reason, then for "no valid reply" the 24 bytes in hex.
// [03 DC panel page] reads another page of the same panel command: 1 = the
// Triggered table (format 2), 2 = chip id, panel label and configuration
// checksum (format 3); layouts in G6PanelProtocol.h. Panel firmware without
// pages answers every page with page 0: check the format byte.
FLASHMEM void CommandProcessor::handleGetPanelBankWindows(uint8_t panel_number, uint8_t page) {
  if (panel_number < 1 || panel_number > ArenaRows::panels()) {
    current_source_->sendResponse(GET_PANEL_BANK_WINDOWS_CMD, 1, "Panel number out of range");
    return;
  }
  if (!panelQueryAllowed(GET_PANEL_BANK_WINDOWS_CMD)) return;
  uint8_t reply[G6::panel_diag_reply_byte_count];
  uint8_t raw[G6::panel_diag_read_byte_count];
  const char *err = "";
  if (isp_.readPanelRecord((uint8_t)(panel_number - 1), G6::cmd_panel_get_bank_windows,
                           reply, raw, &err, page)) {
    current_source_->sendResponse(GET_PANEL_BANK_WINDOWS_CMD, 0, reply, sizeof(reply) - 1);
    return;
  }
  char msg[24 + 2 * sizeof(raw) + 1];
  int n = snprintf(msg, sizeof(msg), "%s:", err);
  for (size_t i = 0; i < sizeof(raw) && n > 0 && (size_t)n + 2 < sizeof(msg); ++i) {
    n += snprintf(msg + n, sizeof(msg) - (size_t)n, "%02x", raw[i]);
  }
  current_source_->sendResponse(GET_PANEL_BANK_WINDOWS_CMD, 1, msg);
}

// SET_PANEL_BANK_WINDOWS (0xDD): [0D DD first last action mode w0 w1 w2 w3],
// panels first..last 1-based, windows u16 LE in ns (violet, blue, green,
// yellow-orange). action 0 = apply in RAM (lost at the panel's next reboot),
// 1 = apply and store in the panel's flash, 2 = erase the stored record and
// return to the panel's build default (mode and windows are then ignored by
// the panel; send zeros). mode 0 = legacy scan, 1 = bank windows.
// The controller checks the request against the panel's limits (one window
// at most 45000 ns, the four at most 48000 ns), so a panel never sees a table
// it would refuse; adds the panel message's check byte; sends the message to
// every panel of the range; keeps away from the panels while they write flash
// (actions 1 and 2); then reads every panel back (panel command 0x06) and
// compares. Blocks for the whole exchange: about 0.1 s for action 0 on 20
// panels, 0.5 s for a store, up to 2 s more when a panel does not answer the
// first read (the first store on a panel formats its filesystem, about 1 s).
//   status 0: payload = [first, last, panels OK, one result byte per panel]:
//             0 = read back and as requested, 1 = no valid reply (absent
//             panel, or firmware without the command), 2 = read back but not
//             as requested, 3 = the panel reports a failed store or erase
//             (actions 1 and 2), 4 = the panel answered with a non-zero
//             status, 5 = the panel holds the table but its scan does not
//             run it yet (flag bit0 clear).
//             Status 0 says the exchange ran; the host checks "panels OK".
//   status 1: a refused request (ASCII reason); nothing was sent.
// After result 1 the panel may still be busy or waiting for a read: send
// STOP_DISPLAY and read it with 0xDC before using the display.
// "As requested" is: the scan runs the active table (flag bit0); action 0
// and 1, active mode and windows equal the request; action 1 also a stored record equal to the request; action 2, no
// stored record and the active table equal to the panel's build default. Send it only to panels whose firmware has the command: older
// firmware shows an error glyph (PE04) and reports result 1.
FLASHMEM void CommandProcessor::handleSetPanelBankWindows(const uint8_t *args) {
  constexpr uint8_t kCmd = SET_PANEL_BANK_WINDOWS_CMD;
  constexpr uint32_t kFlashWaitMs  = 400;    // panel: "up to about 200 ms" after a store or erase
  constexpr uint32_t kApplyWaitMs  = 20;     // RAM only: the scan takes the table before its next frame
  constexpr uint32_t kRetryWaitMs  = 1500;   // first store on a never-formatted panel: about 1 s
  constexpr uint32_t kScanRetryWaitMs = 100; // table accepted, the scan has not taken it yet
  const uint8_t first = args[0], last = args[1], action = args[2], mode = args[3];
  uint16_t w[G6::bank_window_count];
  uint32_t total = 0;
  bool too_long = false;
  for (uint8_t k = 0; k < G6::bank_window_count; ++k) {
    w[k] = (uint16_t)(args[4 + 2 * k] | (args[5 + 2 * k] << 8));
    total += w[k];
    if (w[k] > G6::bank_window_max_ns) too_long = true;
  }
  if (first < 1 || last < first || last > ArenaRows::panels()) {
    current_source_->sendResponse(kCmd, 1, "Panel range out of range");
    return;
  }
  if (action > G6::bank_action_erase) {
    current_source_->sendResponse(kCmd, 1, "Action must be 0 (RAM), 1 (store) or 2 (erase)");
    return;
  }
  if (action != G6::bank_action_erase) {
    if (mode > 1) {
      current_source_->sendResponse(kCmd, 1, "Mode must be 0 (legacy) or 1 (bank windows)");
      return;
    }
    if (too_long) {
      current_source_->sendResponse(kCmd, 1, "A window is longer than 45000 ns");
      return;
    }
    if (total > G6::bank_window_total_max_ns) {
      current_source_->sendResponse(kCmd, 1, "The four windows total more than 48000 ns");
      return;
    }
  }
  if (!panelQueryAllowed(kCmd)) return;

  const uint8_t count = (uint8_t)(last - first + 1);
  uint8_t payload[3 + AC::constants::panel_count_per_frame];
  payload[0] = first;
  payload[1] = last;
  uint8_t *result = payload + 3;
  bool sent[AC::constants::panel_count_per_frame];
  for (uint8_t i = 0; i < count; ++i) {
    sent[i] = isp_.sendPanelBankWindows((uint8_t)(first - 1 + i), action, mode, w);
    Health::watchdogKick();
    PowerInput::service();   // each send takes 2 ms or more: a range must not hold PD off for its whole length
  }
  identity_.forget(first, last);   // the stored identity no longer describes these panels
  // Nothing may reach a panel while it writes flash.
  const uint32_t wait_ms = (action == G6::bank_action_apply) ? kApplyWaitMs : kFlashWaitMs;
  auto keepAway = [&](uint32_t ms) {
    // The analog-in log queue holds about 0.25 s at 500 Hz: keep moving it
    // into the telemetry ring, or a store would lose samples.
    for (uint32_t t0 = millis(); millis() - t0 < ms;) {
      Health::watchdogKick();
      serviceAnalogIn();
      PowerInput::service();   // USB-C PD must be answered within about 15 ms (PowerInput.h)
      delay(1);
    }
  };
  keepAway(wait_ms);

  auto readBack = [&](uint8_t i) -> uint8_t {
    uint8_t reply[G6::panel_diag_reply_byte_count];
    uint8_t raw[G6::panel_diag_read_byte_count];
    const char *err = "";
    if (!sent[i] || !isp_.readPanelRecord((uint8_t)(first - 1 + i), G6::cmd_panel_get_bank_windows,
                                          reply, raw, &err)) {
      return 1;
    }
    if (reply[0] != 0 || reply[1] != G6::bank_reply_format) return 4;
    const uint8_t flags = reply[2];
    // The flag is "the LAST store or erase failed" and stays set through a
    // RAM-only apply: it judges actions 1 and 2 only.
    if (action != G6::bank_action_apply && (flags & G6::bank_flag_store_failed)) return 3;
    const bool stored = (flags & G6::bank_flag_stored_valid) != 0;
    const uint8_t done = (flags & G6::bank_flag_applied) ? 0 : 5;   // 5: the scan does not run it yet
    if (action == G6::bank_action_erase) {
      return (!stored && (flags & G6::bank_flag_match_default)) ? done : 2;
    }
    auto same = [&](const uint8_t *p) {   // p = mode, then 4 x u16 LE
      if (p[0] != mode) return false;
      for (uint8_t k = 0; k < G6::bank_window_count; ++k) {
        if ((uint16_t)(p[1 + 2 * k] | (p[2 + 2 * k] << 8)) != w[k]) return false;
      }
      return true;
    };
    if (!same(reply + 3)) return 2;
    if (action == G6::bank_action_store && !(stored && same(reply + 12))) return 2;
    return done;
  };

  bool retry_flash = false, retry_scan = false;
  for (uint8_t i = 0; i < count; ++i) {
    result[i] = readBack(i);
    if (result[i] == 1 && sent[i] && action != G6::bank_action_apply) retry_flash = true;
    if (result[i] == 5) retry_scan = true;
    Health::watchdogKick();
    serviceAnalogIn();
    PowerInput::service();
  }
  if (retry_flash || retry_scan) {
    // No valid reply after a store or erase: the panel may still be writing
    // (the first store formats its filesystem). Table accepted but not yet
    // run by the scan: it takes it before its next frame. Leave the panels
    // alone once more, then ask those panels again, once.
    keepAway(retry_flash ? kRetryWaitMs : kScanRetryWaitMs);
    for (uint8_t i = 0; i < count; ++i) {
      if ((result[i] == 1 && sent[i] && action != G6::bank_action_apply) || result[i] == 5) {
        result[i] = readBack(i);
      }
      Health::watchdogKick();
      serviceAnalogIn();
      PowerInput::service();
    }
  }
  uint8_t ok = 0;
  for (uint8_t i = 0; i < count; ++i) if (result[i] == 0) ++ok;
  payload[2] = ok;
  current_source_->sendResponse(kCmd, 0, payload, (size_t)3 + count);
}

// SET_PANEL_TRIG_WINDOWS (0xDF): [0C DF first last action w0 w1 w2 w3] or
// [0D DF first last action w0 w1 w2 w3 flags], the Triggered (2P line sync)
// table of panels first..last: four on-times, u16 LE in ns at range 0, used
// for Triggered patterns in bank-window mode; 0 keeps that bank dark. action
// 0 = this session only, 1 = apply and store, 2 = erase (the panel goes back
// to its standard table / 3; send zeros). flags is byte [1] of the panel's
// 0x07: bit0 = Triggered fires on the rising edge of the trigger (absent or 0
// = the falling edge), every other bit must be 0. Every 0x07 sets the edge
// together with the table, so an erase puts the falling edge back. The read
// back checks the edge the panel reports with the table.
// SET_PANEL_INFO (0xD9): [0C D9 first last action type u16 serial u32 date
// u16], the panel label: action 1 = store (one panel: first == last), 2 =
// erase (a range is allowed; send zeros). date = days since 2000-01-01.
// Both go the way of SET_PANEL_BANK_WINDOWS (0xDD): the controller checks the
// request (windows: one at most 45000 ns, the four at most 48000 ns: the
// scan's limits; a rig's line period is the HOST's to check), adds the check
// byte, sends, keeps away while the panels write flash, reads every panel
// back (panel command 0x06 page 1 or 2) and compares.
//   status 0: [first, last, panels OK, one result byte per panel], results as
//             0xDD: 0 as requested, 1 no valid reply, 2 read back but not as
//             requested, 3 the panel reports a failed store or erase, 4 a
//             non-zero panel status or the wrong page format (panel firmware
//             without the command), 5 (0xDF) the table is held but not applied.
//   status 1: a refused request; nothing was sent.
FLASHMEM void CommandProcessor::handleSetPanelRecord(uint8_t kCmd, const uint8_t *args, uint8_t trig_flags) {
  constexpr uint32_t kFlashWaitMs = 400, kApplyWaitMs = 20, kRetryWaitMs = 1500;   // as 0xDD
  const bool trig = (kCmd == SET_PANEL_TRIG_WINDOWS_CMD);
  const uint8_t first = args[0], last = args[1], action = args[2];
  if (trig_flags & ~G6::trig_edge_flags_mask) {
    current_source_->sendResponse(kCmd, 1, "Trigger flags: bit0 = rising edge, every other bit must be 0");
    return;
  }
  // An erase carries zeros: the panel goes back to the falling edge.
  const uint8_t trig_edge = (trig && action != G6::bank_action_erase) ? trig_flags : 0;
  uint8_t body[10] = { action, trig_edge };
  if (action != G6::bank_action_erase) memcpy(body + 2, args + 3, 8);
  const uint8_t *data = body + 2;
  if (first < 1 || last < first || last > ArenaRows::panels()) {
    current_source_->sendResponse(kCmd, 1, "Panel range out of range");
    return;
  }
  if (action > G6::bank_action_erase || (!trig && action == G6::bank_action_apply)) {
    current_source_->sendResponse(kCmd, 1, trig ? "Action must be 0 (session), 1 (store) or 2 (erase)"
                                                : "Action must be 1 (store) or 2 (erase)");
    return;
  }
  if (!trig && action == G6::bank_action_store && last != first) {
    current_source_->sendResponse(kCmd, 1, "A label is stored on one panel: first must equal last");
    return;
  }
  if (trig && action != G6::bank_action_erase) {
    uint32_t total = 0;
    bool too_long = false;
    for (uint8_t k = 0; k < G6::bank_window_count; ++k) {
      const uint16_t w = (uint16_t)(data[2 * k] | (data[2 * k + 1] << 8));
      total += w;
      if (w > G6::bank_window_max_ns) too_long = true;
    }
    if (too_long || total > G6::bank_window_total_max_ns) {
      current_source_->sendResponse(kCmd, 1, too_long ? "A window is longer than 45000 ns"
                                                      : "The four windows total more than 48000 ns");
      return;
    }
  }
  if (!panelQueryAllowed(kCmd)) return;

  const uint8_t panel_cmd = trig ? G6::cmd_panel_set_trig_windows : G6::cmd_panel_set_info;
  const uint8_t page      = trig ? G6::bank_page_trig : G6::bank_page_identity;
  const uint8_t format    = trig ? G6::trig_reply_format : G6::identity_reply_format;
  const uint8_t count = (uint8_t)(last - first + 1);
  uint8_t payload[3 + AC::constants::panel_count_per_frame];
  payload[0] = first;
  payload[1] = last;
  uint8_t *result = payload + 3;
  bool sent[AC::constants::panel_count_per_frame];
  for (uint8_t i = 0; i < count; ++i) {
    sent[i] = isp_.sendPanelSetRecord((uint8_t)(first - 1 + i), panel_cmd, body);
    Health::watchdogKick();
    PowerInput::service();   // as 0xDD
  }
  identity_.forget(first, last);   // the stored identity no longer describes these panels
  auto keepAway = [&](uint32_t ms) {   // nothing may reach a panel while it writes flash
    for (uint32_t t0 = millis(); millis() - t0 < ms;) {
      Health::watchdogKick();
      serviceAnalogIn();
      PowerInput::service();   // USB-C PD must be answered within about 15 ms (PowerInput.h)
      delay(1);
    }
  };
  keepAway(action == G6::bank_action_apply ? kApplyWaitMs : kFlashWaitMs);

  auto readBack = [&](uint8_t i) -> uint8_t {
    uint8_t reply[G6::panel_diag_reply_byte_count];
    uint8_t raw[G6::panel_diag_read_byte_count];
    const char *err = "";
    if (!sent[i] || !isp_.readPanelRecord((uint8_t)(first - 1 + i), G6::cmd_panel_get_bank_windows,
                                          reply, raw, &err, page)) {
      return 1;
    }
    if (reply[0] != 0 || reply[1] != format) return 4;
    const uint8_t flags = reply[2];
    if (action != G6::bank_action_apply && (flags & G6::bank_flag_store_failed)) return 3;
    const bool stored = (flags & G6::bank_flag_stored_valid) != 0;   // bit1 on both pages
    if (!trig) {
      // Page 2: flags, chip id (8), then type, serial, date = reply[11..18].
      if (action == G6::bank_action_erase) return stored ? 2 : 0;
      return (stored && memcmp(reply + 11, data, 8) == 0) ? 0 : 2;
    }
    // Page 1: flags, active trigger flags, active windows = reply[4..11],
    // stored trigger flags (FF = none stored), stored windows = reply[13..20].
    const uint8_t done = (flags & G6::bank_flag_applied) ? 0 : 5;
    const bool derived = (flags & G6::trig_flag_derived) != 0;
    if (action == G6::bank_action_erase) return (!stored && derived && reply[3] == 0) ? done : 2;
    if (derived || reply[3] != trig_edge || memcmp(reply + 4, data, 8) != 0) return 2;
    if (action == G6::bank_action_store &&
        !(stored && reply[12] == trig_edge && memcmp(reply + 13, data, 8) == 0)) return 2;
    return done;
  };

  bool retry = false;
  for (uint8_t i = 0; i < count; ++i) {
    result[i] = readBack(i);
    if ((result[i] == 1 && sent[i] && action != G6::bank_action_apply) || result[i] == 5) retry = true;
    Health::watchdogKick();
    serviceAnalogIn();
    PowerInput::service();
  }
  if (retry) {   // still writing (a first store formats the filesystem), or not applied yet: once more
    keepAway(action == G6::bank_action_apply ? 100 : kRetryWaitMs);
    for (uint8_t i = 0; i < count; ++i) {
      if ((result[i] == 1 && sent[i] && action != G6::bank_action_apply) || result[i] == 5) result[i] = readBack(i);
      Health::watchdogKick();
      serviceAnalogIn();
      PowerInput::service();
    }
  }
  uint8_t ok = 0;
  for (uint8_t i = 0; i < count; ++i) if (result[i] == 0) ++ok;
  payload[2] = ok;
  current_source_->sendResponse(kCmd, 0, payload, (size_t)3 + count);
}

FLASHMEM void CommandProcessor::handleGetPanelInventory(uint8_t first) {
  sendInventoryPage(GET_PANEL_INVENTORY_CMD, first);
}

// Reads and discards a rejected/undelivered bulk payload so the host's
// trailing bytes don't get misparsed as the start of a new command. Two
// give-up conditions, whichever comes first (PR #27 review point 6):
//   - idle: no bytes at all for kIdleTimeoutMs
//   - absolute: kAbsoluteTimeoutMs total, from when draining started,
//     regardless of how many times the idle deadline got reset
// The idle-only bound let a sender pacing bytes just under it keep this call
// "making progress" indefinitely, blocking loop() for minutes over a single
// rejected upload. This is purely resync after a decision that's already
// been made (the command was already rejected), nothing is being preserved,
// so there's no reason to tolerate an unbounded drain the way a real
// transfer's own idle-reset deadline legitimately does.
void CommandProcessor::drainBulkData(uint32_t remaining) {
  static constexpr uint32_t kIdleTimeoutMs     = 5000UL;
  static constexpr uint32_t kAbsoluteTimeoutMs = 15000UL;
  uint8_t buf[256];
  uint32_t start = millis();
  uint32_t t0 = start;
  while (remaining > 0) {
    if ((uint32_t)(millis() - start) > kAbsoluteTimeoutMs) break;
    Health::watchdogKick();  // up to 15 s of draining in loop() context; deadlines below unchanged
    size_t want = (remaining < sizeof(buf)) ? (size_t)remaining : sizeof(buf);
    size_t got = current_source_->readBulkBytes(buf, want);
    if (got) DioPair::hostActivity();    // bytes from the host: PWM host timeout (DioPair.h)
    if (got > 0) {
      remaining -= (uint32_t)got;
      t0 = millis();
    } else {
      if ((uint32_t)(millis() - t0) > kIdleTimeoutMs) break;
      yield();
    }
  }
}

// ---------------------------------------------------------------------------
// The archive index lives in RAM2 (DMAMEM): about 44 KB that RAM1 does not
// have to give up from the stack. Not zeroed at start; see the declaration.
DMAMEM CommandProcessor::ZipEntry
    CommandProcessor::ar_entries_[CommandProcessor::kArchiveMaxEntries];

// handleGetSdArchive: 0x8A, arms a full-SD-content ZIP (store mode) stream.
// Sends a bulk-read response header (8-byte uint64 LE total size) here,
// synchronously (entry collection only stats files, open+size+close; it
// never calls sendRaw() and can't stall a transport). The ZIP bytes
// themselves (headers, file data, data descriptors, central directory,
// EOCD) are streamed asynchronously afterward by serviceArchive(), one
// bounded sendRaw() per loop() call; see the ar_* fields' comment in
// CommandProcessor.h for why (PR #27 review point 2).
//
// ZIP uses data descriptors (flags=0x0008) so CRC/sizes are deferred — the
// total size can be computed before streaming any file data.
// ---------------------------------------------------------------------------

FLASHMEM void CommandProcessor::handleGetSdArchive() {
  uint16_t entry_count = 0;

  // --- Collect root manifest files (the same list GET_PATTERN_BLOCK serves) ---
  static_assert(sizeof(kSdRootFiles) / sizeof(kSdRootFiles[0]) == kBlockRootFileCount,
                "kBlockRootFileCount must be the length of kSdRootFiles");
  for (uint8_t i = 0; i < kBlockRootFileCount; ++i) {
    ZipEntry &e = ar_entries_[entry_count];
    const char *zip_name = kSdRootFiles[i] + 1;   // the path without its leading '/'
    e.name_len = (uint8_t)strlen(zip_name);
    memcpy(e.zip_name, zip_name, e.name_len + 1);
    snprintf(e.sd_path, sizeof(e.sd_path), "%s", kSdRootFiles[i]);
    File f = SD.open(e.sd_path, FILE_READ);
    if (!f) continue;
    e.file_size = (uint32_t)f.size();
    f.close();
    e.crc32 = 0;
    e.lhf_offset = 0;
    ++entry_count;
  }

  // --- Collect pattern files ---
  uint16_t pc = sd_.patternCount();
  for (uint16_t i = 1; i <= pc && entry_count < kArchiveMaxEntries; ++i) {
    const char *name = sd_.patternName(i);
    if (!name) continue;
    ZipEntry &e = ar_entries_[entry_count];
    snprintf(e.zip_name, sizeof(e.zip_name), "patterns/%s", name);
    e.name_len = (uint8_t)strlen(e.zip_name);
    snprintf(e.sd_path, sizeof(e.sd_path), "%s/%s", AC::constants::pattern_dir, name);
    File f = SD.open(e.sd_path, FILE_READ);
    if (!f) continue;
    e.file_size = (uint32_t)f.size();
    f.close();
    e.crc32 = 0;
    e.lhf_offset = 0;
    ++entry_count;
  }

  // --- Pre-compute total ZIP size and per-entry LFH offsets ---
  // Each entry: LFH(30+nlen) + data(file_size) + DataDescriptor(16)
  // Central directory: sum of (46+nlen) per entry
  // EOCD: 22 bytes
  uint32_t offset  = 0;
  uint32_t cd_size = 0;
  for (uint16_t i = 0; i < entry_count; ++i) {
    ar_entries_[i].lhf_offset = offset;
    offset  += 30u + ar_entries_[i].name_len + ar_entries_[i].file_size + 16u;
    cd_size += 46u + ar_entries_[i].name_len;
  }
  uint32_t cd_offset  = offset;
  uint64_t total_size = (uint64_t)cd_offset + cd_size + 22u;

  // --- Send bulk response header (8-byte uint64 LE size, then raw ZIP) ---
  uint8_t size_buf[8] = {};
  memcpy(size_buf, &total_size, sizeof(total_size));
  current_source_->sendResponse(GET_SD_ARCHIVE_CMD, 0, size_buf, sizeof(size_buf));

  // --- Arm the async stream; serviceArchive() sends the ZIP body from loop() ---
  ar_entry_count_ = entry_count;
  ar_entry_idx_    = 0;
  // Empty library (blank/absent SD): the promised total_size is the 22-byte
  // EOCD alone. Arm straight into kEocd — kLocalHeader and kCentralDir both
  // dereference ar_entries_[ar_entry_idx_] before any bound check, so
  // entering either with entry_count == 0 streams a garbage (or stale, since
  // ar_entries_ persists across archives) entry against that promise.
  ar_phase_        = (entry_count == 0) ? ArchivePhase::kEocd
                                        : ArchivePhase::kLocalHeader;
  ar_cd_offset_    = cd_offset;
  ar_cd_size_      = cd_size;
  ar_source_       = current_source_;
  ar_deadline_     = millis() + kArchiveIdleTimeoutMs;
  ar_active_       = true;

  DBG_PRINTF("[cmd] get-sd-archive armed: %u files, %lu bytes\n",
             (unsigned)entry_count, (unsigned long)total_size);
}

// ---------------------------------------------------------------------------
// serviceArchive: one bounded step of the GET_SD_ARCHIVE (0x8A) ZIP stream
// per loop() call. Mirrors serviceDownload()/serviceUpload() (issue #16):
// each phase does at most one sendRaw() (file data is additionally chunked
// to kChunkBytes, same as serviceDownload), checks its return, and aborts
// the WHOLE transfer on the first short write. It never retries a partial
// send inline, per MessageSource::sendRaw()'s documented contract.
// ---------------------------------------------------------------------------

void CommandProcessor::serviceArchive() {
  if (!ar_active_) return;

  if ((int32_t)(millis() - ar_deadline_) >= 0) {
    DBG_PRINTF("[cmd] get-sd-archive idle TIMEOUT at entry %u/%u phase=%u\n",
               (unsigned)ar_entry_idx_, (unsigned)ar_entry_count_,
               (unsigned)ar_phase_);
    abortArchive();
    return;
  }

  static constexpr size_t kChunkBytes = 4096;
  static uint8_t chunk[kChunkBytes];
  static const uint8_t kZeros[kChunkBytes] PROGMEM = {};   // read from flash: 4 KB less of RAM1

  switch (ar_phase_) {
    case ArchivePhase::kLocalHeader: {
      ZipEntry &e = ar_entries_[ar_entry_idx_];
      uint8_t buf[30 + sizeof(e.zip_name)] = {};
      buf[0]=0x50; buf[1]=0x4B; buf[2]=0x03; buf[3]=0x04;  // PK\x03\x04
      buf[4]=20;                                              // version needed 2.0
      buf[6]=0x08;                                            // flags: data descriptor
      buf[26]=(uint8_t)e.name_len;                            // file name length LE
      memcpy(buf + 30, e.zip_name, e.name_len);
      size_t total = 30u + e.name_len;
      size_t sent = ar_source_->sendRaw(buf, total);
      if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
      if (sent < total) { abortArchive(); return; }

      // Hand off to kFileData: open (or fail to open) the entry's file now,
      // once, rather than re-attempting it every tick.
      ar_crc_           = 0xFFFFFFFFu;
      ar_file_remaining_ = e.file_size;
      ar_file_          = SD.open(e.sd_path, FILE_READ);
      ar_phase_         = ArchivePhase::kFileData;
      ar_deadline_      = millis() + kArchiveIdleTimeoutMs;
      break;
    }

    case ArchivePhase::kFileData: {
      if (ar_file_remaining_ == 0) {
        if (ar_file_) ar_file_.close();
        ar_entries_[ar_entry_idx_].crc32 = ar_crc_ ^ 0xFFFFFFFFu;
        ar_phase_ = ArchivePhase::kDataDescriptor;
        break;
      }
      size_t want = (ar_file_remaining_ < kChunkBytes) ? (size_t)ar_file_remaining_ : kChunkBytes;
      if (ar_file_) {
        // File::read() returns int: -1 on I/O error. Check the sign BEFORE
        // narrowing to size_t — the same -1→SIZE_MAX overread serviceDownload
        // guards against (a -1 here would walk crc32_update/sendRaw ~4 GB
        // past the 4 KB chunk buffer).
        int rd = ar_file_.read(chunk, want);
        if (rd > 0) {
          size_t got = (size_t)rd;
          ar_crc_ = G6::crc32_update(ar_crc_, chunk, got);
          size_t sent = ar_source_->sendRaw(chunk, got);
          if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
          if (sent < got) { abortArchive(); return; }
          ar_file_remaining_ -= (uint32_t)got;
          ar_deadline_ = millis() + kArchiveIdleTimeoutMs;
          break;
        }
        // EOF/read-error before ar_file_remaining_ hit 0, so fall back to
        // zero-padding the rest so the ZIP's promised file_size still holds
        // (mirrors the old code's short-file/unavailable-file fallback).
        ar_file_.close();
      }
      // No file open (never opened, or just closed above): zero-pad this tick.
      ar_crc_ = G6::crc32_update(ar_crc_, kZeros, want);
      size_t sent = ar_source_->sendRaw(kZeros, want);
      if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
      if (sent < want) { abortArchive(); return; }
      ar_file_remaining_ -= (uint32_t)want;
      ar_deadline_ = millis() + kArchiveIdleTimeoutMs;
      break;
    }

    case ArchivePhase::kDataDescriptor: {
      ZipEntry &e = ar_entries_[ar_entry_idx_];
      uint8_t dd[16];
      dd[0]=0x50; dd[1]=0x4B; dd[2]=0x07; dd[3]=0x08;
      dd[4] =(uint8_t)e.crc32;          dd[5] =(uint8_t)(e.crc32>>8);
      dd[6] =(uint8_t)(e.crc32>>16);    dd[7] =(uint8_t)(e.crc32>>24);
      dd[8] =(uint8_t)e.file_size;      dd[9] =(uint8_t)(e.file_size>>8);
      dd[10]=(uint8_t)(e.file_size>>16);dd[11]=(uint8_t)(e.file_size>>24);
      dd[12]=(uint8_t)e.file_size;      dd[13]=(uint8_t)(e.file_size>>8);
      dd[14]=(uint8_t)(e.file_size>>16);dd[15]=(uint8_t)(e.file_size>>24);
      size_t sent = ar_source_->sendRaw(dd, sizeof(dd));
      if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
      if (sent < sizeof(dd)) { abortArchive(); return; }

      ++ar_entry_idx_;
      ar_deadline_ = millis() + kArchiveIdleTimeoutMs;
      if (ar_entry_idx_ < ar_entry_count_) {
        ar_phase_ = ArchivePhase::kLocalHeader;
      } else {
        ar_entry_idx_ = 0;  // reused below as the Central Directory index
        ar_phase_ = ArchivePhase::kCentralDir;
      }
      break;
    }

    case ArchivePhase::kCentralDir: {
      ZipEntry &e = ar_entries_[ar_entry_idx_];
      uint8_t buf[46 + sizeof(e.zip_name)] = {};
      buf[0]=0x50; buf[1]=0x4B; buf[2]=0x01; buf[3]=0x02;  // PK\x01\x02
      buf[4]=20;   buf[6]=20;                                // version made by / needed
      buf[8]=0x08;                                           // flags
      buf[16]=(uint8_t)e.crc32;           buf[17]=(uint8_t)(e.crc32>>8);
      buf[18]=(uint8_t)(e.crc32>>16);     buf[19]=(uint8_t)(e.crc32>>24);
      buf[20]=(uint8_t)e.file_size;       buf[21]=(uint8_t)(e.file_size>>8);
      buf[22]=(uint8_t)(e.file_size>>16); buf[23]=(uint8_t)(e.file_size>>24);
      buf[24]=(uint8_t)e.file_size;       buf[25]=(uint8_t)(e.file_size>>8);
      buf[26]=(uint8_t)(e.file_size>>16); buf[27]=(uint8_t)(e.file_size>>24);
      buf[28]=(uint8_t)e.name_len;                           // file name length
      buf[42]=(uint8_t)e.lhf_offset;      buf[43]=(uint8_t)(e.lhf_offset>>8);
      buf[44]=(uint8_t)(e.lhf_offset>>16);buf[45]=(uint8_t)(e.lhf_offset>>24);
      memcpy(buf + 46, e.zip_name, e.name_len);
      size_t total = 46u + e.name_len;
      size_t sent = ar_source_->sendRaw(buf, total);
      if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
      if (sent < total) { abortArchive(); return; }

      ++ar_entry_idx_;
      ar_deadline_ = millis() + kArchiveIdleTimeoutMs;
      if (ar_entry_idx_ >= ar_entry_count_) ar_phase_ = ArchivePhase::kEocd;
      break;
    }

    case ArchivePhase::kEocd: {
      uint8_t eocd[22] = {};
      eocd[0]=0x50; eocd[1]=0x4B; eocd[2]=0x05; eocd[3]=0x06;  // PK\x05\x06
      eocd[8] =(uint8_t)ar_entry_count_;  eocd[9] =(uint8_t)(ar_entry_count_>>8);
      eocd[10]=(uint8_t)ar_entry_count_;  eocd[11]=(uint8_t)(ar_entry_count_>>8);
      eocd[12]=(uint8_t)ar_cd_size_;      eocd[13]=(uint8_t)(ar_cd_size_>>8);
      eocd[14]=(uint8_t)(ar_cd_size_>>16);eocd[15]=(uint8_t)(ar_cd_size_>>24);
      eocd[16]=(uint8_t)ar_cd_offset_;    eocd[17]=(uint8_t)(ar_cd_offset_>>8);
      eocd[18]=(uint8_t)(ar_cd_offset_>>16);eocd[19]=(uint8_t)(ar_cd_offset_>>24);
      size_t sent = ar_source_->sendRaw(eocd, sizeof(eocd));
      if (sent) DioPair::hostActivity();   // bytes the host took: PWM host timeout (DioPair.h)
      if (sent < sizeof(eocd)) { abortArchive(); return; }

      DBG_PRINTF("[cmd] get-sd-archive complete: %u files\n", (unsigned)ar_entry_count_);
      ar_active_ = false;
      break;
    }
  }
}

// Common teardown for an aborted (stalled or timed-out) archive stream.
// serviceArchive() calls this instead of retrying a short sendRaw() inline,
// per MessageSource::sendRaw()'s documented contract.
void CommandProcessor::abortArchive() {
  if (ar_file_) ar_file_.close();
  ar_active_ = false;
}
