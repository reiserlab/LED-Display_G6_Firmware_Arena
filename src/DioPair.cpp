#include "DioPair.h"

#include "ArenaConfig.h"
#include "Telemetry.h"

namespace DioPair {

#ifdef ARENA_HW_DIO34_DIR_PIN

namespace {

constexpr uint8_t kPin[2] = { AC::dio3_data_pin, AC::dio4_data_pin };  // port 3, port 4

struct Edge {
  uint32_t t_us;
  uint8_t  code;   // port | level << 7
  uint16_t count;
};

// Single consumer (main loop). The two pin interrupts share one GPIO IRQ on
// the Teensy 4.1, so they never preempt each other: one producer at a time.
volatile Edge     q_[kQueueLen];
volatile uint8_t  q_head_ = 0;   // written by the interrupt
volatile uint8_t  q_tail_ = 0;   // written by the main loop
volatile bool     throttled_ = false;       // interrupts off until the gap ends
volatile bool     overflow_pending_ = false; // an overflow marker is owed to the ring
volatile uint32_t throttle_ms_ = 0;
volatile uint16_t overflow_episodes_ = 0;
volatile uint32_t win_ms_ = 0;              // start of the current budget window
volatile uint8_t  win_count_ = 0;           // edges accepted in that window
volatile uint16_t edge_count_[2] = { 0, 0 };

uint8_t mode_  = kModeInputs;
uint8_t edges_ = 0;

// ---- PWM (DioPair.h "PWM") ----
constexpr uint32_t kPwmCountsPerUs = 24;   // GPT1 on the 24 MHz peripheral clock (startup.c)
constexpr uint8_t  kPwmIrqPriority = 32;   // above the display (128), SD (96) and Ethernet (64); below the watchdog (0)
constexpr uint32_t kPwmOffNever    = 0xFFFFFFFFu;   // static HIGH: the count is always below it

uint32_t pwm_period_us_ = kPwmPeriodDefaultUs;
uint16_t pwm_duty_[2]   = { 0, 0 };
bool     pwm_running_   = false;
bool     pwm_inited_    = false;
// Read by the interrupt. A port is HIGH while the count is below its value.
volatile uint32_t pwm_off_[2] = { 0, 0 };
volatile uint32_t pwm_top_    = kPwmPeriodDefaultUs * kPwmCountsPerUs - 1;   // compare 1
volatile uint32_t pwm_periods_ = 0;
// Host timeout (DioPair.h). Main loop only.
uint8_t  pwm_timeout_s_  = kPwmTimeoutDefaultS;
bool     pwm_watched_[2] = { false, false };   // duty above 0 set with SET_DIO34_PWM
bool     pwm_timed_out_  = false;
uint8_t  pwm_timeouts_   = 0;
uint32_t host_ms_        = 0;                  // millis() of the last host activity

// The level of both ports follows from the count alone, so a late or merged
// interrupt cannot leave a port at the wrong level for a period.
FASTRUN inline void pwmWriteLevels() {
  uint32_t cnt = GPT1_CNT;
  if (cnt >= pwm_top_) cnt = 0;   // at compare 1 the count restarts one tick later
  digitalWriteFast(AC::dio3_data_pin, cnt < pwm_off_[0] ? HIGH : LOW);
  digitalWriteFast(AC::dio4_data_pin, cnt < pwm_off_[1] ? HIGH : LOW);
}

FASTRUN void pwmIsr() {
  const uint32_t sr = GPT1_SR;
  GPT1_SR = sr;                       // write 1 to clear
  if (sr & GPT_SR_OF1) pwm_periods_ = pwm_periods_ + 1;
  pwmWriteLevels();
  asm volatile("dsb");                // the flag is cleared before the return
}

void pwmStopTimer() {
  if (!pwm_inited_) return;
  GPT1_IR = 0;
  GPT1_CR &= ~GPT_CR_EN;
  GPT1_SR = 0x3F;
  pwm_running_ = false;
}

// Bring the timer and the pins in line with pwm_period_us_ and pwm_duty_.
// `restart`: the period changed (or the timer starts), so the count restarts.
void pwmApply(bool restart) {
  const uint32_t top = pwm_period_us_ * kPwmCountsPerUs - 1;
  uint32_t off[2];
  bool active = false;
  for (uint8_t i = 0; i < 2; ++i) {
    const uint16_t d = pwm_duty_[i];
    if (d == 0)                 off[i] = 0;
    else if (d >= kPwmDutyMax)  off[i] = kPwmOffNever;
    else {
      off[i] = (uint32_t)(((uint64_t)(top + 1) * d) / kPwmDutyMax);
      if (off[i] == 0) off[i] = 1;
      active = true;
    }
  }
  if (!active) {
    pwmStopTimer();
    pwm_off_[0] = off[0];
    pwm_off_[1] = off[1];
    digitalWriteFast(AC::dio3_data_pin, off[0] ? HIGH : LOW);
    digitalWriteFast(AC::dio4_data_pin, off[1] ? HIGH : LOW);
    return;
  }
  if (!pwm_inited_) {
    CCM_CCGR1 |= CCM_CCGR1_GPT1_BUS(CCM_CCGR_ON) | CCM_CCGR1_GPT1_SERIAL(CCM_CCGR_ON);
    GPT1_CR = 0;
    GPT1_CR = GPT_CR_SWR;
    while (GPT1_CR & GPT_CR_SWR) {}
    GPT1_PR = 0;
    // Peripheral clock, restart mode (FRR = 0), count from 0 when enabled.
    GPT1_CR = GPT_CR_CLKSRC(1) | GPT_CR_ENMOD;
    attachInterruptVector(IRQ_GPT1, pwmIsr);
    NVIC_SET_PRIORITY(IRQ_GPT1, kPwmIrqPriority);
    NVIC_ENABLE_IRQ(IRQ_GPT1);
    pwm_inited_ = true;
  }
  const uint32_t ir = GPT_IR_OF1IE
                    | (off[0] != 0 && off[0] != kPwmOffNever ? GPT_IR_OF2IE : 0)
                    | (off[1] != 0 && off[1] != kPwmOffNever ? GPT_IR_OF3IE : 0);
  const bool start = !pwm_running_;
  uint32_t primask;                           // leave the caller's interrupt state as it was
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  const bool irq_was_on = (primask & 1) == 0;
  __disable_irq();
  pwm_off_[0] = off[0];
  pwm_off_[1] = off[1];
  // A compare that is not used gets a value the count never reaches.
  GPT1_OCR2 = (ir & GPT_IR_OF2IE) ? off[0] : kPwmOffNever;
  GPT1_OCR3 = (ir & GPT_IR_OF3IE) ? off[1] : kPwmOffNever;
  if (start || restart) {
    GPT1_CR &= ~GPT_CR_EN;
    pwm_top_ = top;
    GPT1_OCR1 = top;       // in restart mode this write also restarts the count
    GPT1_SR = 0x3F;
    GPT1_IR = ir;
    GPT1_CR |= GPT_CR_EN;  // ENMOD: the count starts at 0
    pwm_running_ = true;
  } else {
    GPT1_IR = ir;
  }
  pwmWriteLevels();        // the level for the new values, now
  if (irq_was_on) __enable_irq();
}

void pwmReset() {
  pwmStopTimer();
  pwm_duty_[0] = pwm_duty_[1] = 0;
  pwm_off_[0] = pwm_off_[1] = 0;
  pwm_watched_[0] = pwm_watched_[1] = false;
  pwm_timed_out_ = false;
}

// Main loop. Drop every duty that SET_DIO34_PWM set when no host was heard.
void pwmCheckTimeout() {
  if (!pwm_watched_[0] && !pwm_watched_[1]) return;
  if (pwm_timeout_s_ == 0) return;
  if ((uint32_t)(millis() - host_ms_) < (uint32_t)pwm_timeout_s_ * 1000u) return;
  uint8_t dropped = 0;
  for (uint8_t i = 0; i < 2; ++i) {
    if (!pwm_watched_[i]) continue;
    pwm_duty_[i] = 0;
    pwm_watched_[i] = false;
    dropped |= (uint8_t)(1u << i);
  }
  pwmApply(false);
  pwm_timed_out_ = true;
  if (pwm_timeouts_ != 0xFF) ++pwm_timeouts_;
  Telemetry::state(Telemetry::ST_PWM_TIMEOUT, dropped, pwm_timeout_s_);
}

uint8_t edgeSel(uint8_t idx) { return (edges_ >> (2 * idx)) & 0x03; }

void detachBoth() {
  detachInterrupt(digitalPinToInterrupt(kPin[0]));
  detachInterrupt(digitalPinToInterrupt(kPin[1]));
}

// Interrupt context. Stop logging on both ports and count the episode NOW, so
// a later reconfiguration cannot hide it.
FASTRUN void throttle(uint32_t now_ms) {
  detachBoth();
  throttle_ms_ = now_ms;
  throttled_ = true;
  overflow_pending_ = true;
  if (overflow_episodes_ != 0xFFFF) overflow_episodes_ = (uint16_t)(overflow_episodes_ + 1);
}

FASTRUN void onEdge(uint8_t idx) {
  if (throttled_) return;
  uint32_t t = micros();
  uint32_t now_ms = millis();
  if ((uint32_t)(now_ms - win_ms_) >= kThrottleMs) {
    win_ms_ = now_ms;
    win_count_ = 0;
  }
  uint8_t next = (uint8_t)((q_head_ + 1) & (kQueueLen - 1));
  if (win_count_ >= kWindowBudget || next == q_tail_) {
    throttle(now_ms);   // over the rate budget, or the main loop is not draining
    return;
  }
  win_count_ = (uint8_t)(win_count_ + 1);
  uint8_t sel = (edges_ >> (2 * idx)) & 0x03;
  // For "both", the level is read just after the edge. A pulse shorter than
  // the interrupt latency can read back as the old level.
  uint8_t lvl = (sel == kEdgeRising)  ? 1
              : (sel == kEdgeFalling) ? 0
              : (digitalReadFast(kPin[idx]) ? 1 : 0);
  uint16_t c = (uint16_t)(edge_count_[idx] + 1);
  edge_count_[idx] = c;
  q_[q_head_].t_us  = t;
  q_[q_head_].code  = (uint8_t)((3 + idx) | (lvl ? kEdgeCodeLevel : 0));
  q_[q_head_].count = c;
  q_head_ = next;
}

FASTRUN void isr3() { onEdge(0); }
FASTRUN void isr4() { onEdge(1); }

// Arm both ports as one step: with interrupts running, port 3 could overflow
// and detach both before port 4 is attached, which would then stay armed.
void attachSelected() {
  static void (*const isr[2])() = { isr3, isr4 };
  noInterrupts();
  for (uint8_t i = 0; i < 2; ++i) {
    uint8_t sel = edgeSel(i);
    if (sel == kEdgeOff) continue;
    attachInterrupt(digitalPinToInterrupt(kPin[i]), isr[i],
                    sel == kEdgeRising ? RISING : sel == kEdgeFalling ? FALLING : CHANGE);
  }
  interrupts();
}

// Move at most `budget` queued edges into the telemetry ring.
void drain(uint8_t budget) {
  while (budget-- && q_tail_ != q_head_) {
    uint8_t i = q_tail_;
    Telemetry::stateAt(q_[i].t_us, Telemetry::ST_DIO_EDGE, q_[i].code, q_[i].count);
    q_tail_ = (uint8_t)((i + 1) & (kQueueLen - 1));
  }
}

// Contention-safe ordering, as CommandProcessor::applyDioRole: the shifter
// drives its A side (our data pins) whenever DIR is LOW.
void toInputs() {
  pinMode(kPin[0], INPUT_PULLDOWN);   // we stop driving FIRST
  pinMode(kPin[1], INPUT_PULLDOWN);   // (pull-down: a defined level where the pins are unconnected, 10-10 v1)
  digitalWrite(AC::dio34_dir_pin, LOW);
}

void toOutputs() {
  digitalWrite(AC::dio34_dir_pin, HIGH);   // shifter A side becomes an input
  // Preload the output latches LOW before OUTPUT mode, or the level from an
  // earlier output session would appear on the BNC for a moment. The pins are
  // compile-time constants so digitalWriteFast() writes the latch (see
  // driveLowEarly() in main.cpp).
  digitalWriteFast(AC::dio3_data_pin, LOW);
  digitalWriteFast(AC::dio4_data_pin, LOW);
  pinMode(AC::dio3_data_pin, OUTPUT);
  pinMode(AC::dio4_data_pin, OUTPUT);
}

}  // namespace

bool present() { return true; }

void begin() {
  pinMode(AC::dio34_dir_pin, OUTPUT);
  toInputs();
  mode_ = kModeInputs;
  edges_ = 0;
}

const char *configure(uint8_t mode, uint8_t edges) {
  if (mode > kModeOutputs) return "mode must be 0=inputs 1=outputs";
  if (edges & ~kEdgesMask) return "edges bits 7:4 are reserved and must be 0";
  if (mode == kModeOutputs && edges != 0) return "edge logging needs mode 0 (inputs)";
  if (mode == mode_ && edges == edges_) return nullptr;   // nothing to change

  detachBoth();
  drain(kQueueLen);     // interrupts are off: keep what was captured so far
  throttled_ = false;   // a pending overflow marker is still written by service()

  if (mode != mode_) {
    pwmReset();   // the timer must not write the pins of an input pair; outputs start LOW
    if (mode == kModeOutputs) toOutputs(); else toInputs();
    mode_ = mode;
  }
  edges_ = edges;
  attachSelected();
  return nullptr;
}

uint8_t  mode()  { return mode_; }
uint8_t  edges() { return edges_; }
uint8_t  level(uint8_t port) {
  return (port == 3 || port == 4) ? (digitalRead(kPin[port - 3]) ? 1 : 0) : 0;
}
uint16_t overflowEpisodes() { return overflow_episodes_; }

const char *setOutput(uint8_t port, bool high) {
  if (port != 3 && port != 4) return "channel must be 3 or 4";
  if (mode_ != kModeOutputs) return "Digital IO 3/4 are inputs - SET_DIO34 (0xAE) mode 1 first";
  // A static level is duty 0 or full: it also ends PWM on this port.
  pwm_duty_[port - 3] = high ? kPwmDutyMax : 0;
  pwm_watched_[port - 3] = false;   // a static output: not subject to the host timeout
  pwmApply(false);
  return nullptr;
}

void outputsOff() {
  if (mode_ != kModeOutputs) return;   // inputs drive nothing
  pwm_duty_[0] = pwm_duty_[1] = 0;
  pwm_watched_[0] = pwm_watched_[1] = false;
  pwmApply(false);
}

PwmState pwm() {
  PwmState s;
  s.period_us = pwm_period_us_;
  s.duty[0]   = pwm_duty_[0];
  s.duty[1]   = pwm_duty_[1];
  s.running   = pwm_running_;
  s.periods   = pwm_periods_;
  s.timeout_s = pwm_timeout_s_;
  s.timed_out = pwm_timed_out_;
  s.timeouts  = pwm_timeouts_;
  return s;
}

const char *setPwm(bool set_duty, uint8_t port, uint16_t duty, bool set_period, uint32_t period_us) {
  if (set_duty && port != 3 && port != 4) return "channel must be 3 or 4";
  if (set_duty && duty > kPwmDutyMax) return "duty must be 0 to 1000";
  if (set_period && (period_us < kPwmPeriodMinUs || period_us > kPwmPeriodMaxUs)) return "period must be 100 to 1000000 us";
  if (mode_ != kModeOutputs) return "Digital IO 3/4 are inputs - SET_DIO34 (0xAE) mode 1 first";
  const bool new_period = set_period && period_us != pwm_period_us_;
  if (new_period) pwm_period_us_ = period_us;
  if (set_duty) {
    pwm_duty_[port - 3] = duty;
    pwm_watched_[port - 3] = duty != 0;
    pwm_timed_out_ = false;
    host_ms_ = millis();
  }
  pwmApply(new_period);
  return nullptr;
}

void setPwmTimeout(uint8_t seconds) {
  pwm_timeout_s_ = seconds;
  host_ms_ = millis();
}

void hostActivity() { host_ms_ = millis(); }
void checkHostTimeout() { pwmCheckTimeout(); }

void service() {
  // Idle cost: three loads and compares.
  drain(kWindowBudget);
  if (overflow_pending_) {
    overflow_pending_ = false;
    Telemetry::state(Telemetry::ST_DIO_EDGE, kEdgeCodeOverflow, overflow_episodes_);
  }
  if (throttled_ && (uint32_t)(millis() - throttle_ms_) >= kThrottleMs) {
    throttled_ = false;
    if (mode_ == kModeInputs) attachSelected();
  }
}

#else  // board without Digital IO 3/4

bool present() { return false; }
void begin() {}
const char *configure(uint8_t, uint8_t) { return "this board has no Digital IO 3/4"; }
uint8_t  mode()  { return kModeInputs; }
uint8_t  edges() { return 0; }
uint8_t  level(uint8_t) { return 0; }
uint16_t overflowEpisodes() { return 0; }
const char *setOutput(uint8_t, bool) { return "this board has no Digital IO 3/4"; }
PwmState pwm() { return PwmState{ kPwmPeriodDefaultUs, { 0, 0 }, false, 0, kPwmTimeoutDefaultS, false, 0 }; }
void setPwmTimeout(uint8_t) {}
void hostActivity() {}
void checkHostTimeout() {}
const char *setPwm(bool, uint8_t, uint16_t, bool, uint32_t) { return "this board has no Digital IO 3/4"; }
void outputsOff() {}
void service() {}

#endif

}  // namespace DioPair
