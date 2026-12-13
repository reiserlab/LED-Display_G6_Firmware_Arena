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
  digitalWrite(kPin[port - 3], high ? HIGH : LOW);
  return nullptr;
}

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
void service() {}

#endif

}  // namespace DioPair
