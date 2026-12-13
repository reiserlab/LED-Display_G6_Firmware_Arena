#include "QwiicBus.h"

#include <Wire.h>

#include "constants.h"

// See QwiicBus.h. Register use follows the Teensy core's WireIMXRT.cpp
// (endTransmission / requestFrom), split into a step function that never
// waits.

namespace QwiicBus {

namespace {

using AC::constants::qwiic_scl_pin;
using AC::constants::qwiic_sda_pin;

IMXRT_LPI2C_t &port = IMXRT_LPI2C3;

enum class State : uint8_t {
  kIdle,      // nothing started
  kRunning,   // command stream being sent / bytes being received
  kDraining,  // error seen, STOP requested, waiting for the bus to go idle
  kDone,      // result ready, waiting for release()
};

constexpr uint32_t kErrorFlags =
    LPI2C_MSR_PLTF | LPI2C_MSR_FEF | LPI2C_MSR_ALF | LPI2C_MSR_NDF;
constexpr uint32_t kErrorIrqs =
    LPI2C_MIER_PLTIE | LPI2C_MIER_FEIE | LPI2C_MIER_ALIE | LPI2C_MIER_NDIE;
constexpr uint32_t kAllFlags = 0x00007F00;  // every write-1-to-clear flag in MSR

volatile State state = State::kIdle;

// One transaction's command stream: START|addr, data..., [START|addr, RECEIVE], STOP.
uint16_t          tx_cmd[kWriteMax + 4];
volatile uint16_t tx_count = 0;
volatile uint16_t tx_index = 0;

uint8_t           out[kReadMax];     // bytes read, or the scan's address list
volatile uint8_t  rx_count = 0;
volatile uint8_t  rx_want  = 0;

volatile uint8_t  result         = kOk;
volatile uint8_t  pending_result = kOk;  // reported once kDraining ends
volatile uint32_t op_start_us    = 0;
volatile uint32_t drain_start_us = 0;

// Scan: a chain of ACK probes, advanced from the interrupt.
volatile bool    scanning    = false;
volatile uint8_t scan_addr   = 0;
volatile uint8_t scan_last   = 0;
volatile uint8_t found_count = 0;
volatile uint32_t scan_start_ms  = 0;
volatile uint32_t scan_budget_ms = 0;

uint32_t clock_hz_ = 100000;

void complete(uint8_t res);

inline uint32_t txFifoCount() { return port.MFSR & 0x07; }
inline uint32_t rxFifoCount() { return (port.MFSR >> 16) & 0x07; }

inline void drainRx() {
  while (rxFifoCount() > 0) {
    const uint8_t b = (uint8_t)port.MRDR;
    if (rx_count < rx_want) out[rx_count++] = b;
  }
}

// Start the queued command stream. Caller holds the LPI2C3 interrupt off, or
// is the interrupt.
void launch() {
  port.MIER = 0;
  port.MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;  // drop anything left in the FIFOs
  port.MSR = kAllFlags;
  tx_index = 0;
  rx_count = 0;
  op_start_us = micros();
  state = State::kRunning;
}

void queueProbe(uint8_t addr) {
  tx_cmd[0] = (uint16_t)(LPI2C_MTDR_CMD_START | (uint32_t)(addr << 1));
  tx_cmd[1] = (uint16_t)LPI2C_MTDR_CMD_STOP;
  tx_count = 2;
  rx_want = 0;
}

// Advance the state machine as far as the hardware allows right now. Never
// waits. Caller holds the LPI2C3 interrupt off, or is the interrupt.
void step() {
  // A scan finishing one probe launches the next, so loop instead of recursing.
  for (;;) {
    if (state == State::kRunning) {
      const uint32_t msr = port.MSR;
      drainRx();

      if (msr & (LPI2C_MSR_ALF | LPI2C_MSR_FEF)) {
        // Arbitration lost or FIFO error: the master has already let go.
        port.MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
        port.MSR = kAllFlags;
        complete(kBusError);
        if (state == State::kRunning) continue;
        return;
      }
      if (msr & (LPI2C_MSR_NDF | LPI2C_MSR_PLTF)) {
        // NACK, or a pin held low too long. Drop the rest of the stream.
        port.MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
        const uint8_t res = (msr & LPI2C_MSR_NDF) ? kNack : kBusError;
        if ((msr & LPI2C_MSR_SDF) || !(msr & LPI2C_MSR_MBF)) {
          // The master has already sent its own STOP (it does after a NACK)
          // or has let go of the bus. Queue nothing more.
          port.MSR = kAllFlags;
          complete(res);
          if (state == State::kRunning) continue;
          return;
        }
        // Still mid-transaction: ask for a STOP and report once it is on the
        // wire, so it cannot be mistaken for the end of the next transaction.
        port.MTDR = LPI2C_MTDR_CMD_STOP;
        port.MSR = msr & kErrorFlags;
        pending_result = res;
        drain_start_us = micros();
        state = State::kDraining;
        port.MIER = LPI2C_MIER_SDIE;
        // fall through to the kDraining check below
      } else {
        while (tx_index < tx_count && txFifoCount() < 4) {
          port.MTDR = tx_cmd[tx_index++];
        }
        if (tx_index >= tx_count && (msr & LPI2C_MSR_SDF) && txFifoCount() == 0) {
          drainRx();
          port.MSR = kAllFlags;
          complete(rx_count >= rx_want ? kOk : kShortRead);
          if (state == State::kRunning) continue;
          return;
        }
        port.MIER = kErrorIrqs | LPI2C_MIER_SDIE
                  | (tx_index < tx_count ? LPI2C_MIER_TDIE : 0)
                  | (rx_want > 0 ? LPI2C_MIER_RDIE : 0);
        return;
      }
    }

    if (state == State::kDraining) {
      const uint32_t msr = port.MSR;
      if ((msr & LPI2C_MSR_SDF) || !(msr & (LPI2C_MSR_MBF | LPI2C_MSR_BBF))) {
        // If the master's own STOP got there first, ours is still queued:
        // drop it so it is not run on an idle bus.
        port.MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
        port.MSR = kAllFlags;
        complete(pending_result);
        if (state == State::kRunning) continue;
      }
      return;
    }
    return;
  }
}

// One transaction finished. For a scan, record it and launch the next probe.
void complete(uint8_t res) {
  port.MIER = 0;
  if (scanning) {
    if (res == kOk && found_count < kReadMax) {
      out[found_count++] = scan_addr;
    } else if (res != kOk && res != kNack) {
      scanning = false;
      result = kBusError;
      state = State::kDone;
      return;
    }
    if ((uint32_t)(millis() - scan_start_ms) >= scan_budget_ms) {
      // Out of time. Checked here as well as in poll() because the chain
      // advances from the interrupt even when loop() is slow.
      scanning = false;
      result = kBusError;
      state = State::kDone;
      return;
    }
    if (scan_addr >= scan_last) {
      scanning = false;
      rx_count = found_count;
      result = kOk;
      state = State::kDone;
      return;
    }
    scan_addr = scan_addr + 1;
    queueProbe(scan_addr);
    launch();  // step()'s loop feeds it
    return;
  }
  result = res;
  state = State::kDone;
}

void configure() {
  Wire1.setClock(clock_hz_);  // timing registers; leaves the master enabled
  // Wire sets RXWATER(1), which only flags two or more received bytes. This
  // module is interrupt-driven, so flag every byte.
  port.MCR = 0;
  port.MFCR = LPI2C_MFCR_RXWATER(0) | LPI2C_MFCR_TXWATER(1);
  port.MIER = 0;
  port.MCR = LPI2C_MCR_MEN;
}

// Reset the master and, if a device is holding SDA low, clock SCL until it
// lets go (up to 9 pulses, as Wire's force_clock does). ~100 us; fault path
// only.
void recoverBus() {
  port.MIER = 0;
  port.MCR = LPI2C_MCR_RST;
  port.MCR = 0;

  const uint32_t sda_mask = digitalPinToBitMask(qwiic_sda_pin);
  const uint32_t scl_mask = digitalPinToBitMask(qwiic_scl_pin);
  const uint32_t sda_mux = *portConfigRegister(qwiic_sda_pin);
  const uint32_t scl_mux = *portConfigRegister(qwiic_scl_pin);
  *portConfigRegister(qwiic_sda_pin) = 5 | 0x10;  // GPIO, open drain via PINCONFIG
  *portSetRegister(qwiic_sda_pin) = sda_mask;
  *portModeRegister(qwiic_sda_pin) |= sda_mask;
  *portConfigRegister(qwiic_scl_pin) = 5 | 0x10;
  *portSetRegister(qwiic_scl_pin) = scl_mask;
  *portModeRegister(qwiic_scl_pin) |= scl_mask;
  delayMicroseconds(10);
  for (int i = 0; i < 9; ++i) {
    if ((*portInputRegister(qwiic_sda_pin) & sda_mask)
        && (*portInputRegister(qwiic_scl_pin) & scl_mask)) {
      break;
    }
    *portClearRegister(qwiic_scl_pin) = scl_mask;
    delayMicroseconds(5);
    *portSetRegister(qwiic_scl_pin) = scl_mask;
    delayMicroseconds(5);
  }
  *portConfigRegister(qwiic_sda_pin) = sda_mux;
  *portConfigRegister(qwiic_scl_pin) = scl_mux;

  configure();
}

void failBus() {
  recoverBus();
  scanning = false;
  result = kBusError;
  state = State::kDone;
}

void isr() {
  step();
  asm volatile("dsb");  // let the flag clears land before the interrupt returns
}

}  // namespace

void begin(uint32_t clock_hz) {
  clock_hz_ = clock_hz;
  Wire1.setSDA(qwiic_sda_pin);
  Wire1.setSCL(qwiic_scl_pin);
  Wire1.begin();
  configure();
  state = State::kIdle;
  attachInterruptVector(IRQ_LPI2C3, isr);
  NVIC_SET_PRIORITY(IRQ_LPI2C3, 208);  // below the display's SPI/DMA/timer interrupts
  NVIC_ENABLE_IRQ(IRQ_LPI2C3);
}

bool busy() { return state != State::kIdle; }

bool startTransfer(uint8_t addr, const uint8_t *wdata, uint8_t wlen, uint8_t rlen) {
  if (state != State::kIdle) return false;
  if (addr > 0x7F || wlen > kWriteMax || rlen > kReadMax) return false;

  uint16_t n = 0;
  if (wlen > 0 || rlen == 0) {
    tx_cmd[n++] = (uint16_t)(LPI2C_MTDR_CMD_START | (uint32_t)(addr << 1));
    for (uint8_t i = 0; i < wlen; ++i) {
      tx_cmd[n++] = (uint16_t)(LPI2C_MTDR_CMD_TRANSMIT | wdata[i]);
    }
  }
  if (rlen > 0) {
    tx_cmd[n++] = (uint16_t)(LPI2C_MTDR_CMD_START | (uint32_t)(addr << 1) | 1u);
    tx_cmd[n++] = (uint16_t)(LPI2C_MTDR_CMD_RECEIVE | (uint32_t)(rlen - 1));
  }
  tx_cmd[n++] = (uint16_t)LPI2C_MTDR_CMD_STOP;

  NVIC_DISABLE_IRQ(IRQ_LPI2C3);
  tx_count = n;
  rx_want = rlen;
  scanning = false;
  launch();
  step();
  NVIC_ENABLE_IRQ(IRQ_LPI2C3);
  return true;
}

bool startScan(uint8_t addr_min, uint8_t addr_max, uint32_t budget_ms) {
  if (state != State::kIdle) return false;
  if (addr_min > addr_max || addr_max > 0x7F) return false;
  if ((uint16_t)(addr_max - addr_min) + 1 > kReadMax) return false;

  NVIC_DISABLE_IRQ(IRQ_LPI2C3);
  scanning = true;
  scan_addr = addr_min;
  scan_last = addr_max;
  found_count = 0;
  scan_start_ms = millis();
  scan_budget_ms = budget_ms;
  queueProbe(addr_min);
  launch();
  step();
  NVIC_ENABLE_IRQ(IRQ_LPI2C3);
  return true;
}

void poll() {
  if (state != State::kRunning && state != State::kDraining) return;

  NVIC_DISABLE_IRQ(IRQ_LPI2C3);
  step();  // also covers a missed interrupt
  const uint32_t now = micros();
  if (state == State::kDraining && (uint32_t)(now - drain_start_us) > kDrainTimeoutUs) {
    // The STOP never showed up. A NACKed address on a healthy bus does not
    // get here, so treat it as a bus fault.
    failBus();
  } else if (state == State::kRunning && (uint32_t)(now - op_start_us) > kOpTimeoutUs) {
    failBus();
  } else if (scanning && (state == State::kRunning || state == State::kDraining)
             && (uint32_t)(millis() - scan_start_ms) >= scan_budget_ms) {
    failBus();
  }
  NVIC_ENABLE_IRQ(IRQ_LPI2C3);
}

bool done() { return state == State::kDone; }

uint8_t status() { return result; }

const uint8_t *data() { return out; }

uint8_t dataLen() { return rx_count; }

void release() {
  NVIC_DISABLE_IRQ(IRQ_LPI2C3);
  port.MIER = 0;
  scanning = false;
  state = State::kIdle;
  NVIC_ENABLE_IRQ(IRQ_LPI2C3);
}

}  // namespace QwiicBus
