#include "Health.h"
#include "DioPair.h"

namespace Health {

Stats stats;

namespace {

constexpr uint32_t kMagic    = 0x48364C54;  // "H6LT" — main-loop breadcrumb
constexpr uint32_t kIsrMagic = 0x48364952;  // "H6IR" — ISR / watchdog record

// Below PJRC's CrashReport fault record (0x2027FF80) at the top of OCRAM:
// breadcrumb at 0x2027FF40 (1 line), ISR/watchdog record at 0x2027FEC0 (3 lines).
// Not in any linker section, so neither startup.c's .bss clear nor the .data
// copy touches them; the telemetry ring ends at 0x2027F000 below them.
volatile Breadcrumb *const crumb =
    reinterpret_cast<volatile Breadcrumb *>(0x2027FF40);
volatile IsrRecord *const isr =
    reinterpret_cast<volatile IsrRecord *>(0x2027FEC0);

inline uint32_t computeCheck(uint32_t magic, uint8_t last_op, uint8_t op_arg,
                             uint8_t slow_op, uint32_t stamp_us, uint32_t slow_us) {
  return ~(magic ^ ((uint32_t)last_op | ((uint32_t)op_arg << 8) |
                    ((uint32_t)slow_op << 16)) ^ stamp_us ^ slow_us);
}

inline void seal() {
  crumb->check = computeCheck(crumb->magic, crumb->last_op, crumb->op_arg,
                              crumb->slow_op, crumb->stamp_us, crumb->slow_us);
  // OCRAM is write-back cached: push the line to memory so it survives a
  // reset that fires before any natural eviction (see Health.h header).
  arm_dcache_flush(const_cast<Breadcrumb *>(crumb), sizeof(Breadcrumb));
}

// Two XOR checksums (XOR so the lite hooks can update them incrementally:
// check ^= old_word ^ new_word): check0 over line 0's context words 0..6,
// check_all over every word except the two checksums (words 0..6, 8..22).
inline uint32_t computeIsrCheck0(const volatile IsrRecord *r) {
  const volatile uint32_t *w = reinterpret_cast<const volatile uint32_t *>(r);
  uint32_t x = 0;
  for (uint32_t i = 0; i < 7; ++i) x ^= w[i];
  return ~x;
}
inline uint32_t computeIsrCheckAll(const volatile IsrRecord *r) {
  const volatile uint32_t *w = reinterpret_cast<const volatile uint32_t *>(r);
  uint32_t x = 0;
  for (uint32_t i = 0; i < 7; ++i) x ^= w[i];
  for (uint32_t i = 8; i < sizeof(IsrRecord) / 4 - 1; ++i) x ^= w[i];
  return ~x;
}

inline uint32_t readPrimask() {
  uint32_t pm;
  asm volatile("mrs %0, primask" : "=r"(pm));  // the Teensy core has no __get_primask()
  return pm;
}

// Seal the ISR record under a brief IRQ mask: a higher-priority ISR landing
// between the checksum computation and its store would otherwise leave the
// record inconsistent. Masked for two checksums + a cache flush (a few hundred
// cycles); the RTWDOG IRQ simply pends for that long.
inline void sealIsr() {
  uint32_t pm = readPrimask();
  __disable_irq();
  isr->check0    = computeIsrCheck0(isr);
  isr->check_all = computeIsrCheckAll(isr);
  arm_dcache_flush(const_cast<IsrRecord *>(isr), sizeof(IsrRecord));
  if (!pm) __enable_irq();
}

// ---- RTWDOG (WDOG3) ----------------------------------------------------------
// Bench facts (2026-09-12, 86eeb4a): CS reset default 0x2520 (UPDATE, CLK=LPO,
// RCS, CMD32EN); after our programming CS reads 0x35E0 (+PRES, +EN, +INT);
// after a WATCHDOG reset the block keeps its registers (CS 0x31E0 = still EN,
// RCS clear) — the RTWDOG is not reset by the SRC reset it causes. And the
// tick with PRES (/256) is ~500 Hz, i.e. the "LPO" feeding it is 128 kHz on
// this silicon, not the 32 kHz the first build assumed (250 ticks expired in
// ~0.5 s instead of 2 s). So: the tick rate is MEASURED at boot from WDOG3_CNT
// and TOVAL derived from it; the bus clock gate (CCM_CCGR5_WDOG3, never opened
// by the Teensy core) is enabled before any access; and success is judged by
// the EN / TOVAL readback after a settle, not by RCS (already 1 at reset).
constexpr uint16_t kTovalProvisional = 0xFFFF;  // while measuring / during boot: >= 2 min at 500 Hz
// Kick-path diagnostics (see Health.h): CNT sampled around every refresh.
uint16_t wd_cnt_before_max_ = 0;
uint16_t wd_cnt_after_min_  = 0xFFFF;
uint16_t wd_cnt_after_max_  = 0;
constexpr uint32_t kSpinMax          = 100000;  // bounded: a mis-programmed RTWDOG must never brick boot
constexpr uint32_t kSettleUs         = 300;     // > 2 LPO clocks at 32 kHz; reconfiguration latency

bool     wd_compiled_ = (HEALTH_WATCHDOG) != 0;
bool     wd_wanted_   = (HEALTH_WATCHDOG) != 0;  // runtime desire (SET_TELEMETRY bit4+bit6 clears)
bool     wd_armed_    = false;                   // hardware enabled (or unknown after a failed disable)
bool     wd_starve_   = false;
bool     wd_failed_   = false;                   // the LAST reprogramming failed verification
bool     wd_irq_installed_ = false;
uint8_t  wd_suspend_  = 0;
bool     wd_cmd32_    = true;   // refresh-key width in effect (from the CS readback)
uint32_t wd_cs_boot_  = 0;      // WDOG3_CS as found before the first programming (reset default / retained)
uint32_t wd_cs_last_  = 0;      // WDOG3_CS read back after the last programming attempt
bool     wd_cs_boot_captured_ = false;
uint32_t wd_tick_hz_  = 0;      // measured counter tick rate (0 = not measured yet)
uint16_t wd_toval_normal_ = 0;  // ticks for watchdog_timeout_ms
uint16_t wd_toval_longop_ = 0;  // ticks for watchdog_longop_ms (capped at 0xFFFF)
uint8_t  wd_verify_   = 0;      // last verification: bit0 RCS timeout, bit1 EN mismatch, bit2 TOVAL mismatch,
                                // bit3 tick rate fell back to default, bit4 retried with the other key width

inline uint32_t readPrimaskWd() { uint32_t pm; asm volatile("mrs %0, primask" : "=r"(pm)); return pm; }

inline void rtwdogGateOn() {
  CCM_CCGR5 |= CCM_CCGR5_WDOG3(CCM_CCGR_ON);
  asm volatile("dsb");
  if (!wd_cs_boot_captured_) {
    wd_cs_boot_ = WDOG3_CS;
    wd_cmd32_   = (wd_cs_boot_ & WDOG_CS_CMD32EN) != 0;
    wd_cs_boot_captured_ = true;
  }
}

// Refresh key width must match the CMD32EN mode in effect.
inline void rtwdogRefresh() {
  if (wd_cmd32_) {
    WDOG3_CNT = 0xB480A602UL;
  } else {
    WDOG3_CNT = 0xA602; WDOG3_CNT = 0xB480;
  }
}

inline bool rtwdogSpin(uint32_t bit) {
  for (uint32_t i = 0; i < kSpinMax; ++i) {
    if (WDOG3_CS & bit) return true;
  }
  return false;
}

inline void spinUs(uint32_t us) {
  uint32_t t0 = micros();
  while ((uint32_t)(micros() - t0) < us) {}
}

// One programming attempt with the given unlock key width. NXP order: unlock
// key(s) -> TOVAL, WIN, CS IMMEDIATELY (the 128-bus-clock reconfiguration
// window opens at the unlock; nothing polled in between) -> then settle and
// verify from the readback.
bool rtwdogAttempt(bool enable, uint16_t toval, bool key32) {
  uint32_t primask = readPrimaskWd();
  __disable_irq();
  if (key32) {
    WDOG3_CNT = 0xD928C520UL;                 // 32-bit unlock
  } else {
    WDOG3_CNT = 0xC520; WDOG3_CNT = 0xD928;   // 16-bit unlock sequence (within 16 bus clocks)
  }
  WDOG3_TOVAL = toval;
  WDOG3_WIN   = 0;
  WDOG3_CS    = WDOG_CS_CMD32EN | WDOG_CS_CLK(1) | WDOG_CS_PRES | WDOG_CS_UPDATE
              | WDOG_CS_INT | (enable ? WDOG_CS_EN : 0);
  // Only the unlock and the three writes above are time-critical. The wait for
  // RCS runs with interrupts back on: the reconfiguration takes LPO clocks
  // (30 us each), and holding off the 500 us analog-in sampler tick that long
  // made it find its conversion unfinished at the next tick (a missed pair).
  // NXP's driver keeps interrupts off through the wait; that is not needed
  // here because no interrupt handler writes the watchdog (kicks run in loop()
  // only, see Health.h). Keep it that way. A caller that already has
  // interrupts masked still waits masked.
  if (!primask) __enable_irq();
  bool rcs = rtwdogSpin(WDOG_CS_RCS);   // informational: RCS may already read 1 (reset default)
  spinUs(kSettleUs);                    // let the reconfiguration latch (<= 2 LPO clocks)
  wd_cs_last_ = WDOG3_CS;
  wd_cmd32_   = (wd_cs_last_ & WDOG_CS_CMD32EN) != 0;
  uint32_t toval_rb = WDOG3_TOVAL & 0xFFFF;
  uint8_t v = 0;
  if (!rcs)                                            v |= 0x01;
  if (((wd_cs_last_ & WDOG_CS_EN) != 0) != enable)     v |= 0x02;
  if (toval_rb != toval)                               v |= 0x04;
  wd_verify_ = (wd_verify_ & 0x18) | v;   // keep the tick-fallback / retried bits
  bool ok = (v & 0x06) == 0;              // EN + TOVAL as programmed = success; RCS is advisory
  if (ok) rtwdogRefresh();                // the new period starts now
  return ok;
}

// Program the RTWDOG (enable/disable, timeout). Retries once with the other
// unlock key width if the first attempt does not verify.
bool rtwdogProgram(bool enable, uint16_t toval) {
  rtwdogGateOn();
  wd_verify_ &= 0x08;  // clear everything but the tick-fallback bit
  bool key32 = wd_cmd32_;
  if (rtwdogAttempt(enable, toval, key32)) return true;
  wd_verify_ |= 0x10;
  return rtwdogAttempt(enable, toval, !key32);
}

void installWdogIrq();

// Arm (or re-arm) with the given timeout; on failure the hardware state is
// unknown, so `armed` is only cleared when a DISABLE is confirmed.
bool rtwdogApply(bool enable, uint16_t toval) {
  if (enable) installWdogIrq();
  bool ok = rtwdogProgram(enable, toval);
  wd_failed_ = !ok;
  if (ok) wd_armed_ = enable;
  else if (enable) wd_armed_ = true;   // assume the worst: it may be running
  return ok;
}

// Measure the counter tick rate: sync to a CNT edge, then time >= 64 ticks
// (bounded 400 ms). Needs the watchdog enabled and counting (provisional
// TOVAL 0xFFFF, so no expiry during the measurement).
uint32_t rtwdogMeasureTickHz() {
  uint32_t t_start = micros();
  uint32_t c0 = WDOG3_CNT & 0xFFFF;
  while ((WDOG3_CNT & 0xFFFF) == c0) {
    if ((uint32_t)(micros() - t_start) > 400000UL) return 0;
  }
  uint32_t t0 = micros();
  uint32_t start = WDOG3_CNT & 0xFFFF;
  uint32_t ticks = 0, dt = 0;
  for (;;) {
    ticks = ((WDOG3_CNT & 0xFFFF) - start) & 0xFFFF;
    dt = micros() - t0;
    if (ticks >= 64 || dt > 400000UL) break;
  }
  if (ticks < 4 || dt == 0) return 0;
  return (uint32_t)(((uint64_t)ticks * 1000000ULL + dt / 2) / dt);
}

void computeTovals(uint32_t tick_hz) {
  // Calibrated against the bench: expiry = (TOVAL - offset) / tick_hz after the last kick.
  uint64_t n = ((uint64_t)tick_hz * watchdog_timeout_ms + 500) / 1000 + watchdog_offset_ticks;
  uint64_t l = ((uint64_t)tick_hz * watchdog_longop_ms  + 500) / 1000 + watchdog_offset_ticks;
  wd_toval_normal_ = (uint16_t)(n > 0xFFFF ? 0xFFFF : (n < 2 ? 2 : n));
  wd_toval_longop_ = (uint16_t)(l > 0xFFFF ? 0xFFFF : l);
}

// Early, provisional arming (called from begin(), first thing in setup()):
// opens the clock gate, captures the CS reset/retained default, kicks a
// watchdog that is still running from before a watchdog reset (the block
// keeps its registers), and programs a long provisional timeout so the boot
// sequence (blink, SD mount, USB settle) is protected but never clipped.
void rtwdogEarlyArm() {
  rtwdogGateOn();
  if (wd_cs_boot_ & WDOG_CS_EN) rtwdogRefresh();  // retained from the previous incarnation
  rtwdogApply(true, kTovalProvisional);
}

}  // namespace

// Pre-reset interrupt. Naked so the exception frame is still exactly at MSP
// (Teensy runs everything on MSP): frame[5] = LR, frame[6] = PC of the
// context that was executing when the watchdog expired — the hung main loop,
// or the ISR that was spinning (an equal-or-higher priority ISR, e.g. the
// LPSPI IRQs at priority 0, cannot be preempted: then only the reset
// happens and isr_last says which ISR was entered last). The reset follows
// within 128 bus clocks; spin so a stray return can never re-enter. Writes
// ONLY the ISR record — the breadcrumb may be mid-mark() and stays untouched.
extern "C" void health_rtwdog_isr_c(uint32_t *frame, uint32_t exc_return) {
  // ~128 bus clocks until the reset: context into line 0, seal + flush THAT
  // line first, then the count lines. A partial flush still yields the context.
  isr->wdog_prev_isr = isr->isr_last;  // keep the identity of what was active (D4): ISR_WDOG overwrites isr_last below
  isr->wdog_pc       = frame[6];
  isr->wdog_lr       = frame[5];
  isr->wdog_xpsr     = frame[7];      // IPSR bits 0-8: 0 = thread, else the interrupted exception number
  isr->wdog_excret   = exc_return;    // bit 3 set = thread mode preempted, clear = another handler
  isr->wdog_stamp_us = micros();
  isr->wdog_fired    = 1;
  isr->isr_last      = ISR_WDOG;
  isr->check0        = computeIsrCheck0(isr);
  arm_dcache_flush(const_cast<IsrRecord *>(isr), 32);                       // line 0: context
  isr->check_all     = computeIsrCheckAll(isr);
  arm_dcache_flush(const_cast<uint32_t *>(isr->cnt), sizeof(IsrRecord) - 32);  // lines 1-2: counts
  for (;;) {}
}

namespace {
__attribute__((naked)) void rtwdogISR() {
  asm volatile("mrs r0, msp\n\tmov r1, lr\n\tb health_rtwdog_isr_c");  // r1 = EXC_RETURN
}
void installWdogIrq() {
  if (wd_irq_installed_) return;
  attachInterruptVector(IRQ_RTWDOG, rtwdogISR);
  NVIC_SET_PRIORITY(IRQ_RTWDOG, 0);  // preempt everything preemptible
  NVIC_ENABLE_IRQ(IRQ_RTWDOG);
  wd_irq_installed_ = true;
}
}  // namespace

// PJRC's fault record at the top of OCRAM (cores/teensy4/CrashReport.cpp): the
// fault handler writes len = 11 words first and the CRC last. Nothing
// initializes that RAM, so after a program upload or a power-up it can hold
// arbitrary bytes, which GET_CRASHREPORT 0xCC would pass on as a record with a
// nonsense length. A length other than 11 cannot come from the fault handler:
// zero the 44-byte record then, so len == 0 means "no fault recorded", as the
// README says. A record with len == 11 is never touched here, valid CRC or
// not: a bad CRC means a damaged or interrupted capture, which is evidence.
// The core's breadcrumb words at 0x2027FFC0 are not touched either.
void clearGarbageCrashRecord() {
  static_assert(sizeof(arm_fault_info_struct) == 44, "PJRC fault record layout changed");
  constexpr uint32_t kWords = sizeof(arm_fault_info_struct) / 4;
  uint32_t *rec = reinterpret_cast<uint32_t *>(crashreport_addr);
  if (rec[0] == kWords || rec[0] == 0) return;   // a record, or already empty (the core's clear leaves temp/time)
  for (uint32_t w = 0; w < kWords; ++w) rec[w] = 0;
  arm_dcache_flush(rec, kWords * sizeof(uint32_t));   // this RAM is cached; a reset would lose the write
}

void begin() {
  // Reset cause — capture once, then clear (w1c) so the NEXT boot reports only
  // its own cause instead of every sticky flag since power-on.
  stats.reset_cause = SRC_SRSR;
  SRC_SRSR = stats.reset_cause;
  clearGarbageCrashRecord();

  // Harvest the previous boot's breadcrumb. Copy out first: the validity check
  // reads several fields and the volatile pointer would re-read each one.
  Breadcrumb prev;
  prev.magic    = crumb->magic;
  prev.last_op  = crumb->last_op;
  prev.op_arg   = crumb->op_arg;
  prev.slow_op  = crumb->slow_op;
  prev.stamp_us = crumb->stamp_us;
  prev.slow_us  = crumb->slow_us;
  prev.check    = crumb->check;
  if (prev.magic == kMagic &&
      prev.check == computeCheck(prev.magic, prev.last_op, prev.op_arg,
                                 prev.slow_op, prev.stamp_us, prev.slow_us)) {
    stats.prev_valid    = true;
    stats.prev_last_op  = prev.last_op;
    stats.prev_op_arg   = prev.op_arg;
    stats.prev_slow_op  = prev.slow_op;
    stats.prev_stamp_us = prev.stamp_us;
    stats.prev_slow_us  = prev.slow_us;
  }

  // Harvest the previous boot's ISR / watchdog record — independently.
  // Context (line 0) and counts (lines 1-2) validate independently: the
  // watchdog ISR flushes line 0 first, so a reset that cut the capture short
  // still yields pc/lr/xpsr/excret with the counts reported as zero.
  if (isr->magic == kIsrMagic && isr->check0 == computeIsrCheck0(isr)) {
    stats.prev_isr_valid     = true;
    stats.prev_isr_last      = isr->isr_last;
    stats.prev_wdog_fired    = isr->wdog_fired != 0;
    stats.prev_wdog_pc       = isr->wdog_pc;
    stats.prev_wdog_lr       = isr->wdog_lr;
    stats.prev_wdog_xpsr     = isr->wdog_xpsr;
    stats.prev_wdog_excret   = isr->wdog_excret;
    stats.prev_wdog_prev_isr = isr->wdog_prev_isr;
    if (isr->check_all == computeIsrCheckAll(isr)) {
      stats.prev_isr_count = isr->isr_count;
      for (uint32_t i = 0; i < ISR_ID_COUNT; ++i) stats.prev_isr_cnt[i] = isr->cnt[i];
    }
  }
  // Rollback safety: builds fb11681..eca07f6 kept a 32 B ISR record at
  // 0x2027FF20 with the same magic. Invalidate it so a rolled-back firmware
  // never harvests that stale record as "the previous boot".
  {
    volatile uint32_t *old_magic = reinterpret_cast<volatile uint32_t *>(0x2027FF20);
    *old_magic = 0;
    arm_dcache_flush(const_cast<uint32_t *>(old_magic), 32);
  }

  // Fresh live records for this boot.
  crumb->magic        = kMagic;
  crumb->last_op      = OP_IDLE;
  crumb->op_arg       = 0;
  crumb->slow_op      = OP_IDLE;
  crumb->pad_         = 0;
  crumb->stamp_us     = 0;
  crumb->slow_us      = 0;
  crumb->reserved_[0] = 0;
  crumb->reserved_[1] = 0;
  crumb->reserved_[2] = 0;
  seal();

  isr->magic         = kIsrMagic;
  isr->isr_last      = ISR_NONE;
  isr->wdog_fired    = 0;
  isr->wdog_prev_isr = 0;
  isr->pad_          = 0;
  isr->wdog_pc       = 0;
  isr->wdog_lr       = 0;
  isr->wdog_stamp_us = 0;
  isr->wdog_xpsr     = 0;
  isr->wdog_excret   = 0;
  isr->isr_count     = 0;
  for (uint32_t i = 0; i < ISR_ID_COUNT; ++i) isr->cnt[i] = 0;
  for (uint32_t i = 0; i < 6; ++i) isr->reserved_[i] = 0;
  sealIsr();

  stats.loop_win_start_us = micros();

  if (wd_compiled_ && wd_wanted_) rtwdogEarlyArm();
}

void loopTick() {
  uint32_t now = micros();
  if (stats.loop_count != 0) {  // first entry only sets the baseline (skips setup())
    uint32_t dt = now - stats.loop_last_entry_us;
    if (dt > stats.loop_max_us)     stats.loop_max_us     = dt;
    if (dt > stats.loop_win_max_us) stats.loop_win_max_us = dt;
  }
  stats.loop_last_entry_us = now;
  ++stats.loop_count;

  // Roll the 1 s window: publish the completed window's max, start a new one.
  if (now - stats.loop_win_start_us >= 1000000UL) {
    stats.loop_max_1s_us    = stats.loop_win_max_us;
    stats.loop_win_max_us   = 0;
    stats.loop_win_start_us = now;
  }

  watchdogKick();
}

// ---- CPU load (see Health.h) ------------------------------------------------
namespace {
bool     load_started_ = false;
uint32_t load_last_cyc_ = 0;
uint32_t load_last_ms_  = 0;
uint32_t load_win_start_ms_ = 0;
uint64_t load_acc_[LOAD_SECTION_COUNT] = {0};
uint32_t load_min_[LOAD_SECTION_COUNT] = {0xFFFFFFFFUL, 0xFFFFFFFFUL, 0xFFFFFFFFUL, 0xFFFFFFFFUL, 0xFFFFFFFFUL};
uint64_t load_win_cyc_ = 0;
uint32_t load_win_loops_ = 0;
// Interrupt side. Written only inside the PRIMASK critical sections of the
// isrEnter* / isrExit* hooks; the main loop reads and clears it masked too.
volatile uint32_t load_isr_acc_ = 0;
volatile uint32_t load_isr_start_ = 0;
volatile uint8_t  load_isr_depth_ = 0;

inline void loadIsrEnter() {   // call with interrupts masked
  if (load_isr_depth_ == 0) load_isr_start_ = ARM_DWT_CYCCNT;
  load_isr_depth_ = (uint8_t)(load_isr_depth_ + 1);
}
inline void loadIsrExit() {    // call with interrupts masked
  if (load_isr_depth_ == 0) return;   // unbalanced exit: ignore
  load_isr_depth_ = (uint8_t)(load_isr_depth_ - 1);
  if (load_isr_depth_ == 0) load_isr_acc_ = load_isr_acc_ + (ARM_DWT_CYCCNT - load_isr_start_);
}

uint32_t loadTakeIsrCycles() {
  uint32_t pm = readPrimask();
  __disable_irq();
  uint32_t c = load_isr_acc_;
  load_isr_acc_ = 0;
  if (!pm) __enable_irq();
  return c;
}

// Start a new window at `now_ms`, dropping whatever was accumulated.
void loadRestartWindow(uint32_t now_ms) {
  for (uint8_t s = 0; s < LOAD_SECTION_COUNT; ++s) load_acc_[s] = 0;
  load_win_cyc_ = 0;
  load_win_loops_ = 0;
  load_win_start_ms_ = now_ms;
  (void)loadTakeIsrCycles();
}

void loadPublish(uint32_t now_ms) {
  uint32_t isr_cyc = loadTakeIsrCycles();
  const uint64_t win = load_win_cyc_;
  uint32_t total = 0;
  for (uint8_t s = 0; s < LOAD_SECTION_COUNT; ++s) {
    uint64_t idle = (uint64_t)load_win_loops_ * load_min_[s];
    uint64_t busy = (load_acc_[s] > idle) ? (load_acc_[s] - idle) : 0;
    uint32_t pm_s = (uint32_t)(busy * 1000ULL / win);   // <= 1000: busy <= acc <= win
    load.section_permille[s] = (uint16_t)pm_s;
    total += pm_s;
  }
  uint32_t isr_pm = (uint32_t)((uint64_t)isr_cyc * 1000ULL / win);
  uint32_t win_ms = now_ms - load_win_start_ms_;
  load.busy_permille = (uint16_t)total;                 // <= 1000: the sections partition the window
  if (total > load.busy_permille_max) load.busy_permille_max = (uint16_t)total;
  load.isr_permille  = (uint16_t)(isr_pm > 1000 ? 1000 : isr_pm);
  load.loops_per_s   = (uint32_t)((uint64_t)load_win_loops_ * F_CPU_ACTUAL / win);
  load.window_ms     = (uint16_t)(win_ms > 0xFFFF ? 0xFFFF : win_ms);
  if (load.windows != 0xFFFF) ++load.windows;
  loadRestartWindow(now_ms);
}
}  // namespace

Load load;

void loadMark(uint8_t section) {
  uint32_t now = ARM_DWT_CYCCNT;
  uint32_t now_ms = millis();
  if (!load_started_) {         // the first mark only sets the baseline (skips setup())
    load_started_ = true;
    load_last_cyc_ = now;
    load_last_ms_ = now_ms;
    loadRestartWindow(now_ms);  // also drops interrupt time from setup()
    return;
  }
  uint32_t d = now - load_last_cyc_;
  uint32_t d_ms = now_ms - load_last_ms_;
  load_last_cyc_ = now;
  load_last_ms_ = now_ms;
  if (d_ms >= load_max_section_ms) {
    // One section ran so long that the 32-bit cycle counter may have wrapped
    // (7.16 s at 600 MHz): a firmware upload, an SD format, panel programming.
    // The cycle count is not trustworthy, so drop this window and count it.
    if (load.windows_dropped != 0xFFFF) ++load.windows_dropped;
    loadRestartWindow(now_ms);
    return;
  }
  load_acc_[section] += d;
  if (d < load_min_[section]) load_min_[section] = d;
  load_win_cyc_ += d;
  if (section == LOAD_OUTPUT) {
    ++load_win_loops_;
    if (load_win_cyc_ >= F_CPU_ACTUAL) loadPublish(now_ms);
  }
}

void mark(uint8_t op, uint8_t arg) {
  crumb->last_op  = op;
  crumb->op_arg   = arg;
  crumb->stamp_us = micros();
  seal();
}

void clear() {
  uint8_t op = crumb->last_op;
  if (op != OP_IDLE) {  // outer clear() of a nested mark: nothing to measure
    uint32_t dt = micros() - crumb->stamp_us;
    if (dt > crumb->slow_us) {
      crumb->slow_us = dt;
      crumb->slow_op = op;
    }
    crumb->last_op = OP_IDLE;
    crumb->op_arg  = 0;
    seal();
  }
}

uint8_t isrEnter(uint8_t id) {
  uint32_t pm = readPrimask();
  __disable_irq();                      // whole update + seal masked (E1): SDHC at 96 preempts these hooks
  uint8_t prev   = isr->isr_last;
  isr->isr_last  = id;
  isr->isr_count = isr->isr_count + 1;
  if (id < ISR_ID_COUNT) isr->cnt[id] = isr->cnt[id] + 1;
  sealIsr();
  loadIsrEnter();
  if (!pm) __enable_irq();
  return prev;
}

void isrExit(uint8_t prev) {
  uint32_t pm = readPrimask();
  __disable_irq();
  isr->isr_last = prev;                 // restore, don't clear: the PIT trampoline's marker survives the callback
  sealIsr();
  loadIsrExit();
  if (!pm) __enable_irq();
}

// XOR checksum => a field change updates `check` by XOR-ing old^new of that
// word. Keeps the cached copy self-consistent without a flush; a natural
// eviction mid-update or a nested seal can leave the MEMORY copy stale for a
// moment, fixed by the next sealIsr(). Good enough for a diagnostic marker.
// Both lite hooks are read-modify-write sequences on a record shared by nested
// ISRs of different priorities (USB 113 / SDHC 110 / PIT 122 all at 128, the
// refresh callback sealing inside the PIT wrapper): a higher-priority wrapped
// ISR landing between the read and the store would lose a count and leave the
// checksum inconsistent with the fields (Codex D1). So the whole update runs
// under a PRIMASK-preserving critical section — a handful of instructions,
// still no cache flush.
uint8_t isrEnterLite(uint8_t id) {
  uint32_t pm = readPrimask();
  __disable_irq();
  uint8_t  prev  = isr->isr_last;
  uint32_t w0    = (uint32_t)prev | ((uint32_t)isr->wdog_fired << 8) | ((uint32_t)isr->wdog_prev_isr << 16) | ((uint32_t)isr->pad_ << 24);
  uint32_t w1    = (uint32_t)id   | ((uint32_t)isr->wdog_fired << 8) | ((uint32_t)isr->wdog_prev_isr << 16) | ((uint32_t)isr->pad_ << 24);
  uint32_t c_old = isr->isr_count;
  uint32_t d0    = w0 ^ w1;                          // line-0 word 1 changed: both checksums
  uint32_t dall  = d0 ^ (c_old ^ (c_old + 1));
  isr->isr_last  = id;
  isr->isr_count = c_old + 1;
  if (id < ISR_ID_COUNT) {
    uint32_t p_old = isr->cnt[id];
    isr->cnt[id]   = p_old + 1;
    dall ^= (p_old ^ (p_old + 1));
  }
  isr->check0    = isr->check0 ^ d0;
  isr->check_all = isr->check_all ^ dall;
  loadIsrEnter();
  if (!pm) __enable_irq();
  return prev;
}

void isrExitLite(uint8_t prev) {
  uint32_t pm = readPrimask();
  __disable_irq();
  uint32_t hi = ((uint32_t)isr->wdog_fired << 8) | ((uint32_t)isr->wdog_prev_isr << 16) | ((uint32_t)isr->pad_ << 24);
  uint32_t w0 = (uint32_t)isr->isr_last | hi;
  uint32_t w1 = (uint32_t)prev          | hi;
  isr->isr_last  = prev;
  isr->check0    = isr->check0 ^ (w0 ^ w1);
  isr->check_all = isr->check_all ^ (w0 ^ w1);
  loadIsrExit();
  if (!pm) __enable_irq();
}

// ---- PIT vector trampoline (ISR_PIT) ---------------------------------------------
// IntervalTimer::begin() re-attaches the core's pit_isr on every call, so the
// wrapper has to be (re)installed after each (re)arm; wrapPitVector() is
// idempotent and skips a vector that is already the trampoline or is the
// core's unused_interrupt_vector (nothing to measure).
namespace {
void (*saved_pit_isr)(void) = nullptr;
void pitTramp() {
  uint8_t p = isrEnterLite(ISR_PIT);
  saved_pit_isr();
  isrExitLite(p);
}
}  // namespace

extern "C" void unused_interrupt_vector(void);

void wrapPitVector() {
  void (*cur)(void) = _VectorsRam[IRQ_PIT + 16];
  if (cur == pitTramp || cur == nullptr || cur == unused_interrupt_vector) return;
  saved_pit_isr = cur;
  attachInterruptVector(IRQ_PIT, pitTramp);
}

uint8_t  slowOp()   { return crumb->slow_op; }
uint32_t slowUs()   { return crumb->slow_us; }
uint8_t  isrLast()  { return isr->isr_last; }
uint32_t isrCount() { return isr->isr_count; }

// ---- watchdog API ---------------------------------------------------------------

void watchdogBegin() {
  if (!wd_compiled_ || !wd_wanted_) return;
  if (!wd_armed_) rtwdogEarlyArm();          // begin() was skipped or failed: try again
  // The readable counter's rate (~127 Hz here) IS the comparator's rate (two-
  // point bench calibration, Health.h); fall back to 127 if unmeasurable.
  wd_tick_hz_ = rtwdogMeasureTickHz();
  if (wd_tick_hz_ == 0) { wd_tick_hz_ = watchdog_tick_hz_fallback; wd_verify_ |= 0x08; }
  else wd_verify_ &= (uint8_t)~0x08;
  computeTovals(wd_tick_hz_);   // 127 Hz: 444 ticks = 2.0 s, 4000 = 30 s (incl. the 190-tick offset)
  rtwdogApply(true, wd_toval_normal_);
}

void watchdogKick() {
  // Every path that keeps the controller alive also enforces the PWM host
  // timeout (DioPair.h), the long blocking operations included. Main context.
  DioPair::checkHostTimeout();
  if (!wd_armed_ || wd_starve_) return;  // starve test lives HERE so every kick path honours it
  uint16_t before = (uint16_t)(WDOG3_CNT & 0xFFFF);   // ticks since the previous effective refresh
  rtwdogRefresh();
  uint16_t after  = (uint16_t)(WDOG3_CNT & 0xFFFF);   // 0..1 if the refresh zeroed the counter
  if (before > wd_cnt_before_max_) wd_cnt_before_max_ = before;
  if (after  < wd_cnt_after_min_)  wd_cnt_after_min_  = after;
  if (after  > wd_cnt_after_max_)  wd_cnt_after_max_  = after;
  ++stats.wdog_kicks;
}

bool watchdogSetEnabled(bool on) {
  if (!wd_compiled_) return true;
  wd_wanted_ = on;
  if (wd_suspend_ > 0) return true;  // applied when the long-op window closes
  if (on == wd_armed_ && !wd_failed_) return true;
  return rtwdogApply(on, wd_toval_normal_);
}

bool watchdogSuspend() {
  if (wd_suspend_++ > 0) return true;  // nested: outer window already open
  if (!wd_armed_) return true;
  return rtwdogApply(true, wd_toval_longop_);
}

bool watchdogResume() {
  if (wd_suspend_ == 0) return true;
  if (--wd_suspend_ > 0) return true;
  if (!wd_compiled_) return true;
  if (!wd_wanted_) return wd_armed_ ? rtwdogApply(false, wd_toval_normal_) : true;
  return rtwdogApply(true, wd_toval_normal_);
}

void watchdogStarve(bool on) { wd_starve_ = on; }

uint8_t watchdogFlags() {
  uint8_t f = 0;
  if (wd_armed_)                                    f |= 0x01;
  if (stats.reset_cause & SRC_SRSR_WDOG3_RST_B)     f |= 0x02;
  if (stats.prev_isr_valid && stats.prev_wdog_fired) f |= 0x04;
  if (wd_compiled_)                                 f |= 0x08;
  if (wd_suspend_ > 0)                              f |= 0x10;
  if (wd_starve_)                                   f |= 0x20;
  if (wd_failed_)                                   f |= 0x40;
  return f;
}

bool watchdogArmed() { return wd_armed_; }
uint32_t watchdogCsAtBoot() { return wd_cs_boot_; }
uint32_t watchdogCsNow()    { return WDOG3_CS; }
uint32_t watchdogTickHz()   { return wd_tick_hz_; }
uint16_t watchdogCntBeforeMax() { return wd_cnt_before_max_; }
uint16_t watchdogCntAfterMin()  { return wd_cnt_after_min_ == 0xFFFF ? 0 : wd_cnt_after_min_; }
uint16_t watchdogCntAfterMax()  { return wd_cnt_after_max_; }
uint16_t watchdogCntNow()       { return (uint16_t)(WDOG3_CNT & 0xFFFF); }
uint32_t watchdogTovalNow() { return WDOG3_TOVAL & 0xFFFF; }
uint8_t  watchdogVerify()   { return wd_verify_; }

}  // namespace Health
