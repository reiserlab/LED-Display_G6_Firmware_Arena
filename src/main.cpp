#include <Arduino.h>
#include "NetworkManager.h"
#include "SerialManager.h"
#include "SpiManager.h"
#include "SdManager.h"
#include "CommandProcessor.h"
#include "Health.h"
#include "ArenaRows.h"
#include "Version.h"
#include "Telemetry.h"
#include "PanelReply.h"
#include "BootDiag.h"
#include "DioPair.h"
#include "PowerInput.h"
#include "Metronome.h"

NetworkManager   net;
SerialManager    serial;
SpiManager       spi;
SdManager        sd;
CommandProcessor cmdProc(net, serial, spi, sd);

// DEBUG_SERIAL diagnostics default OFF so web serial clients get a clean
// command/response channel on fresh connect without needing to send a mute
// command first. CIPO capture scripts enable explicitly via SET_DIAG_OUTPUT
// (0xC3). State persists across USB reconnects but resets on power cycle.
volatile bool g_dbg_on = false;

#ifdef DEBUG_SERIAL
static bool ipPrinted = false;
#endif

void blinkStartupPattern();
void setupInterruptPriorities();
void wrapDriverVectors();

// Make a pin a LOW output without a HIGH glitch: preload the output latch,
// then switch to OUTPUT -- the same order SpiManager::begin() uses for the CS
// lines. The pin is a template argument so digitalWriteFast() always sees a
// compile-time constant: with a runtime pin it falls back to digitalWrite(),
// which on a pin still in INPUT mode sets the pull instead of the latch.
template <uint8_t Pin>
static inline void driveLowEarly() {
  digitalWriteFast(Pin, LOW);
  pinMode(Pin, OUTPUT);
}

void setup() {
  // FIRST: capture + clear the reset cause and harvest the previous boot's
  // breadcrumb before anything else runs (GET_HEALTH 0xCA, issue #50).
  Health::begin();
  // Telemetry ring (0xA8/0xA9): keep a valid OCRAM ring from the previous boot
  // (the crash dump) or initialise it, then append STATE(boot). After
  // Health::begin() — the boot record carries the reset cause + breadcrumb.
  Telemetry::begin();
  // Active panel rows from EEPROM (ArenaRows.h), before anything builds or
  // sends a frame.
  ArenaRows::begin();

  // DIO1/DIO2 direction pins (D36, D34 -> SN74LVC1T45 DIR) have no pull-down
  // on any board (10-10 v1 and v2, 10-14, 12-18 schematics), so they float
  // after every power-up and warm reset until CommandProcessor::begin()
  // applies the boot roles, ~2.4 s later (after the boot blink). A shifter
  // floating into A->B can drive into an instrument output cabled to that
  // BNC. Hold both LOW
  // (B->A, BNC is an input) from here on. The data pins (D37, D35) stay at
  // their INPUT default, so nothing contends with the shifters' A-side outputs;
  // begin() still sets the final roles (port 1 out_programmable, port 2
  // in_trigger). Same on every variant (hardware issue #24).
  driveLowEarly<AC::constants::do1_dir_pin>();
  driveLowEarly<AC::constants::do2_dir_pin>();
#ifdef ARENA_HW_DIO34_DIR_PIN
  // Boards with an undriven DIO3/DIO4 direction pin (arena_10-14 and
  // arena_10-10 v2: D40, no pull-down; see hw/ArenaConfig_10_14.h): same
  // treatment, so both ports come up as inputs.
  driveLowEarly<AC::dio34_dir_pin>();
#endif

#ifdef DEBUG_SERIAL
  Serial.begin(115200);
  delay(50);  // let CDC settle so this print isn't lost before the host attaches
  // TEMPORARY crash-loop diagnostic -- remove once root-caused.
  {
    SentinelPrint diag;
    // Build identity — same values GET_FIRMWARE_VERSION (0xCB) reports (src/Version.h).
    diag.printf("=== G6 arena controller fw %s%s (%s) built %s, %ux%u panels%s ===\n",
                AC::version::fw_git_sha, AC::version::fw_git_dirty ? "-dirty" : "",
                AC::version::fw_git_branch, AC::version::fw_build_date,
                (unsigned)ArenaRows::rows(),
                (unsigned)AC::constants::panel_count_per_frame_col,
                AC::version::fw_debug_build ? " DEBUG_SERIAL" : "");
    uint32_t srsr = Health::stats.reset_cause;  // SRC_SRSR itself is cleared by Health::begin()
    if (Health::stats.prev_isr_valid && Health::stats.prev_wdog_fired) {
      diag.printf("=== WATCHDOG reset: previous boot hung at pc=0x%08lX lr=0x%08lX (isr entries %lu) ===\n",
                  (unsigned long)Health::stats.prev_wdog_pc, (unsigned long)Health::stats.prev_wdog_lr,
                  (unsigned long)Health::stats.prev_isr_count);
    }
    if (Health::stats.prev_valid) {
      diag.printf("=== health breadcrumb from previous boot: op=%u arg=0x%02X at %lu us; slowest op=%u %lu us ===\n",
                  (unsigned)Health::stats.prev_last_op, (unsigned)Health::stats.prev_op_arg,
                  (unsigned long)Health::stats.prev_stamp_us,
                  (unsigned)Health::stats.prev_slow_op, (unsigned long)Health::stats.prev_slow_us);
    }
    diag.printf("=== SRC_SRSR (reset cause) = 0x%08lX ===\n", (unsigned long)srsr);
    if (srsr & SRC_SRSR_IPP_USER_RESET_B)     diag.println("  IPP_USER_RESET_B (reset pin / button)");
    if (srsr & SRC_SRSR_CSU_RESET_B)          diag.println("  CSU_RESET_B");
    if (srsr & SRC_SRSR_WDOG_RST_B)           diag.println("  WDOG_RST_B (watchdog 1 timeout)");
    if (srsr & SRC_SRSR_WDOG3_RST_B)          diag.println("  WDOG3_RST_B (watchdog 3 timeout)");
    if (srsr & SRC_SRSR_LOCKUP_SYSRESETREQ)   diag.println("  LOCKUP_SYSRESETREQ (CPU lockup or software SCB_AIRCR reset)");
    if (srsr & SRC_SRSR_JTAG_RST_B)           diag.println("  JTAG_RST_B");
    if (srsr & SRC_SRSR_JTAG_SW_RST)          diag.println("  JTAG_SW_RST");
    if (srsr & SRC_SRSR_IPP_RESET_B)          diag.println("  IPP_RESET_B (power-on reset)");
    if (srsr & SRC_SRSR_TEMPSENSE_RST_B)      diag.println("  TEMPSENSE_RST_B");
    diag.printf("=== telemetry ring: %s, boot_count=%lu next_seq=%lu pending=%lu B dropped=%lu ===\n",
                Telemetry::keptAcrossReset() ? "KEPT across reset" : "initialised",
                (unsigned long)Telemetry::bootCount(), (unsigned long)Telemetry::nextSeq(),
                (unsigned long)Telemetry::pendingBytes(), (unsigned long)Telemetry::dropped());
    if (CrashReport) {
      diag.println("=== CrashReport (previous reset) ===");
      diag.print(CrashReport);
      diag.println("=====================================");
    } else {
      diag.println("=== no CrashReport (not a CPU fault) ===");
    }
  }
#endif

  // Analog Out to 0 V before anything slow: after a warm reset the DAC still
  // holds the last commanded level, and the blink below takes ~2.5 s.
  cmdProc.initAnalogOut();

  // LED_BUILTIN is shared with SCK on SPI bus B0 (D13). Drive the boot blink
  // BEFORE SPI.begin() takes over the pin — never digitalWrite(LED_BUILTIN, ...)
  // after the SPI bus is up, or the SCK will glitch during traffic.
  blinkStartupPattern();

  // DEBUG BISECT: NetworkManager::begin() (QNEthernet) hangs the whole board
  // (including USB) on this unit, which has no Ethernet link. Disabled so
  // the bench build stays usable over USB/SPI. See debug write-up before
  // restoring — root cause not yet fixed.
  // net.begin();
  serial.begin();
  cmdProc.begin();
  // Power input (arena_10-10 v2: eFuse PG / IMON, FUSB302). After begin():
  // needs Wire and the ADC resolution. Leaves the chip in its power-up state.
  // (A POWER_INPUT_PD_AT_BOOT build starts PD at the end of setup().)
  PowerInput::begin();
  spi.begin();  // waits out panel_power_settle_ms before driving any CS line
#ifdef PERF_ASYNC_FRAME
  // The metronome: the one timer behind the spread send and the analog
  // sampling. From here on it owns ADC1 (Analog In 1) and ADC2 (Analog In 2
  // and, on boards with the power input, the supply current). A failure (no free timer channel)
  // leaves the display unable to start: armRefreshTimer() then refuses and
  // records STATE(timer_fail).
  if (!Metronome::begin()) {
    Telemetry::state(Telemetry::ST_TIMER_FAIL, Metronome::beginError(), (uint16_t)Metronome::kHz);
  }
#endif
  sd.begin();  // mounts BUILTIN_SDCARD for Modes 2/3/4; safe with no card

  // A watchdog or software reset restarts the controller in ALL_OFF, but the
  // panels are persistent and still show the last frame of the interrupted
  // trial — blank them now so "controller idle" also means "arena dark".
  cmdProc.blankPanelsAtBoot();

  setupInterruptPriorities();

  // LAST: measure the RTWDOG tick rate and program the real 2 s timeout
  // (Health::begin() already armed it with a long provisional timeout, so the
  // boot above was protected but never clipped). From here loop() must kick
  // it every iteration or the controller resets WITH the breadcrumb +
  // telemetry ring intact (the #50 hang becomes a self-healing reboot).
  Health::watchdogBegin();

  // ISR breadcrumb coverage for the core/driver vectors we cannot instrument
  // from inside (USB-CDC, SDIO, LPSPI): thin trampolines around whatever is
  // attached by now, so a wedge with an unpreemptable interrupt storm shows
  // isr_last = 4/5/6 instead of "main loop at X, ISR none".
  wrapDriverVectors();

  // Second blank burst (a RETRY, ~0.4 s after the first because watchdogBegin()'s
  // calibration sits between them): on a forced watchdog reset the first burst reached
  // 18 of 20 panels and an all-off sent seconds later blanked the other two (bench
  // 2026-09-13). Why those two missed the first burst is not established; a panel that
  // misses both stays lit while the controller reports ALL_OFF — verified per reset on
  // the bench, not by the firmware (there is no panel acceptance readback).
  cmdProc.blankPanelsAtBoot();

#ifdef POWER_INPUT_PD_AT_BOOT
  // Bench build (LAB-365): negotiate USB-C PD now, as the last step before
  // loop() takes over the polling: nothing after this blocks in setup(). A
  // source that is still advertising answers within tens of ms; one that has
  // stopped needs the Soft_Reset opener and takes about 0.9 s (bench
  // 2026-12-15). If there is no contract in time, PD is turned off again, so
  // the chip never acknowledges a message that the slow first loop passes
  // would leave unanswered. The watchdog is kicked first, so the bounded
  // 1500 ms wait stays under its 2 s.
  if (PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr) {
    Health::watchdogKick();
    PowerInput::serviceUntilSettled(1500);
    if (!PowerInput::contract()) PowerInput::pdStop(true);
    Health::watchdogKick();   // the first loop passes are slow: start them with a full window
  }
#endif
}

// The external-trigger input path (BNC "Digital IO 2 (5V)"/J4 -> U3 SN74LVC1T45
// -> J30 shunt -> R216 -> TNY.EINT fanout -> all panels' EINT/GP45) is now set
// up by CommandProcessor::begin() as DIO role `in_trigger` on port 2
// (SET_DIO_ROLE 0xAC, #135) — the old setupExternalTriggerInput() here flipped
// U3.DIR after begin() had made D35 an output, leaving D35 driving the EINT
// net against U3 (boot contention). applyDioRole tri-states D35 first.

void loop() {
  Health::loopTick();         // 0.  loop-iteration timing + count (GET_HEALTH 0xCA, #50)
  // Must run BEFORE net.serviceTcp(): net_'s client_ is a single reused slot,
  // so if the client owning an active 0x84/0x85/0x8A transfer disconnected,
  // serviceTcp() below would silently swap in a brand-new client on the same
  // slot and start parsing/streaming its bytes before this ever got a chance
  // to see the OLD (dead) connection state (PR #27 review point 5).
  cmdProc.serviceDisconnects();
  // net.serviceTcp();           // 1a. Accept TCP client, read and parse commands
  serial.serviceUsb();        // 1b. Read and parse commands from USB CDC
  Health::loadMark(Health::LOAD_INPUT);      // CPU load sections (Health.h): a mark ENDS its section
  cmdProc.processCommand();   // 2.  Handle one parsed command per source
  Health::loadMark(Health::LOAD_COMMANDS);
  cmdProc.serviceDisplay();   // 3.  Re-transmit current frame at refresh rate
  Health::loadMark(Health::LOAD_DISPLAY);
  cmdProc.serviceAnalogIn();  // 3.  Logged analog-in samples -> telemetry ring; one compare when idle
  PowerInput::service();      // 3.  eFuse PG / IMON, USB-C PD polling (arena_10-10 v2); a few compares on other boards
  DioPair::service();         // 3.  Digital IO 3/4 input edges -> telemetry ring; one compare when idle
  PanelReply::service();      // 3.  Panel reply check: at most one telemetry record pair per second
  Telemetry::service();       // 3a. Telemetry ring: heap guard + synthetic producer (T1); one compare when idle
  cmdProc.serviceDownload();  // 3b. Stream one 0x84 download chunk, if one is in flight
  cmdProc.serviceUpload();    // 3c. Stream one 0x85 upload chunk, if one is in flight
  cmdProc.serviceArchive();   // 3d. Stream one 0x8A archive step, if one is in flight
  cmdProc.serviceI2c();       // 3d2. Qwiic I2C bridge: timeouts, deferred 0xB0/0xB1 reply
  cmdProc.serviceLateBootBlank(); // 3e. Late boot blank + presence scan (once, retried once), after the panels' PE window
  cmdProc.serviceLedScan();   // 3g. Bench LED scan step (arena_10-10 v2 bench builds); nothing otherwise
  cmdProc.serviceInventory(); // 3f. Fingerprint one panel, if a sweep is pending and the display is idle
  cmdProc.serviceIdentity();  // 3h. Read one page of one panel's identity, if a sweep is pending and the display is idle
  Health::loadMark(Health::LOAD_BACKGROUND);
  // net.flushResponses();       // 4a. Send queued responses over TCP
  serial.flushResponses();    // 4b. Send queued responses over USB CDC

#ifdef DEBUG_SERIAL
  if (!ipPrinted && Serial && net.ipAddress()[0] != '\0') {
    DBG_PRINTF("MAC: %s  IP: %s\n", net.macAddress(), net.ipAddress());
    ipPrinted = true;
  }
#endif
  Health::loadMark(Health::LOAD_OUTPUT);     // closes the loop pass (must stay the last statement)
}

void blinkStartupPattern() {
  static constexpr uint8_t  LED_PIN  = LED_BUILTIN;
  static constexpr uint32_t SHORT_MS = 100;
  static constexpr uint32_t LONG_MS  = 300;
  static constexpr uint32_t PAUSE_MS = 100;
  static constexpr uint32_t GROUP_PAUSE_MS = 300;

  pinMode(LED_PIN, OUTPUT);

  // Morse "OK": O = long long long, K = long short long.
  const uint32_t pattern[][3] = {
      { LONG_MS, LONG_MS,  LONG_MS },
      { LONG_MS, SHORT_MS, LONG_MS },
  };

  for (size_t g = 0; g < sizeof(pattern) / sizeof(pattern[0]); ++g) {
    if (g > 0) delay(GROUP_PAUSE_MS);
    for (size_t i = 0; i < sizeof(pattern[0]) / sizeof(pattern[0][0]); ++i) {
      digitalWriteFast(LED_PIN, HIGH);
      delay(pattern[g][i]);
      digitalWriteFast(LED_PIN, LOW);
      delay(PAUSE_MS);
    }
  }
}

void setupInterruptPriorities() {
  // Ethernet, then SDIO last. SD reads happen in the main loop (Modes 2/3/4),
  // so the SDHC IRQ stays below Ethernet.
  //
  // The LPSPI3/LPSPI4 lines used to be set to priority 0 here. Nothing in this
  // firmware attaches an LPSPI vector (SpiManager's async path completes via
  // the DMA channel ISRs / EventResponder), so that was dead configuration —
  // but at priority 0 an LPSPI interrupt, if one ever fired, could not be
  // preempted by the RTWDOG pre-reset IRQ (also 0) and we would lose the PC
  // capture. They now stay at the core default (128). (2026-09-13)
  NVIC_SET_PRIORITY(IRQ_LPSPI4, 128);
  NVIC_SET_PRIORITY(IRQ_LPSPI3, 128);
  NVIC_SET_PRIORITY(IRQ_ENET,   64);
  NVIC_SET_PRIORITY(IRQ_SDHC1,  96);  // USDHC1 drives the built-in SD slot
}

// ---------------------------------------------------------------------------
// ISR breadcrumb trampolines (Health.h ISR_USB / ISR_SDHC / ISR_LPSPI).
// Installed AFTER every begin() so the saved handler is whatever the core and
// drivers attached. A vector still pointing at the core's
// unused_interrupt_vector is left alone (nothing to measure; wrapping it would
// only hide a spurious-interrupt fault).
// ---------------------------------------------------------------------------

extern "C" void unused_interrupt_vector(void);

namespace {

void (*saved_usb_isr)(void)    = nullptr;
void (*saved_sdhc_isr)(void)   = nullptr;
void (*saved_lpspi3_isr)(void) = nullptr;
void (*saved_lpspi4_isr)(void) = nullptr;

void usbTramp()    { uint8_t p = Health::isrEnterLite(Health::ISR_USB);   saved_usb_isr();    Health::isrExitLite(p); }
void sdhcTramp()   { uint8_t p = Health::isrEnterLite(Health::ISR_SDHC);  saved_sdhc_isr();   Health::isrExitLite(p); }
void lpspi3Tramp() { uint8_t p = Health::isrEnterLite(Health::ISR_LPSPI); saved_lpspi3_isr(); Health::isrExitLite(p); }
void lpspi4Tramp() { uint8_t p = Health::isrEnterLite(Health::ISR_LPSPI); saved_lpspi4_isr(); Health::isrExitLite(p); }

bool wrapVector(IRQ_NUMBER_t irq, void (**saved)(void), void (*tramp)(void)) {
  void (*cur)(void) = _VectorsRam[irq + 16];
  if (cur == nullptr || cur == unused_interrupt_vector || cur == tramp) return false;
  *saved = cur;
  attachInterruptVector(irq, tramp);
  return true;
}

}  // namespace

void wrapDriverVectors() {
  bool usb   = wrapVector(IRQ_USB1,   &saved_usb_isr,    usbTramp);
  bool sdhc  = wrapVector(IRQ_SDHC1,  &saved_sdhc_isr,   sdhcTramp);
  bool spi3  = wrapVector(IRQ_LPSPI3, &saved_lpspi3_isr, lpspi3Tramp);
  bool spi4  = wrapVector(IRQ_LPSPI4, &saved_lpspi4_isr, lpspi4Tramp);
  (void)usb; (void)sdhc; (void)spi3; (void)spi4;
#ifdef DEBUG_SERIAL
  // DBG_PRINTF is gated on g_dbg_on (false during setup) and could never print
  // here; use the boot-banner path, which is sentinel-framed and never blocks.
  SentinelPrint diag;
  diag.printf("=== isr breadcrumb trampolines: usb=%d sdhc=%d lpspi3=%d lpspi4=%d (0 = vector unused, not wrapped) ===\n",
              (int)usb, (int)sdhc, (int)spi3, (int)spi4);
#endif
}
