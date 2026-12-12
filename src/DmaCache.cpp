// Keeps the Teensy core's DMA buffer area (the DMAMEM section at the bottom
// of OCRAM: USB serial, Ethernet and lwIP buffers) out of the data cache.
//
// Why: the core's USB serial receive path invalidates a receive buffer's
// cache lines when it re-arms the buffer, but a speculative read by the CPU
// can load that line again before the next packet arrives. The packet then
// lands in memory while the CPU keeps reading the old bytes, and the firmware
// parses a command the host sent eight packets earlier. Bench evidence
// (2026-12-11, 30 panels, 400 fps, non-blocking frame send, frame-scan output
// on): a check inside usb_serial_read() found 17 stale reads in 1.5 million
// packets. With the buffers made no-access outside the driver's own reads,
// no fault fired and no read was stale in 3.07 million, so no code reads the
// buffers in between. With this area uncached, none in 1.49 million.
//
// The window is set from startup_middle_hook(), which the core calls after
// it configures the cache and before it starts USB, so no transfer is in
// flight. It starts at 0x20200000 and is the smallest power of two (64 KiB or
// more) that covers the whole DMAMEM section; the first part of the heap that
// follows the section inside the window is uncached too.
//
// There is nothing to call: the core runs the hook by itself.
#include <Arduino.h>

extern "C" unsigned long _heap_start;   // first address after the DMAMEM section (.bss.dma)

namespace {
constexpr uint32_t kBase   = 0x20200000UL;  // bottom of OCRAM, where .bss.dma starts
constexpr uint32_t kOcram  = 0x80000UL;     // 512 KiB of OCRAM
// The core's configure_cache() uses MPU regions 0..10. Where regions overlap
// the higher number wins, so this one overrides the cached OCRAM region.
constexpr uint32_t kRegion = 11;
}  // namespace

// Called by the core's reset handler after it has configured the cache and
// the MPU and before it starts USB. Only SysTick runs at this point, and it
// does not touch this memory.
extern "C" FLASHMEM void startup_middle_hook(void) {
  const uint32_t used = (uint32_t)&_heap_start - kBase;
  uint32_t size_log2 = 16;                               // 64 KiB minimum
  while ((1UL << size_log2) < used && (1UL << size_log2) < kOcram) ++size_log2;
  if ((1UL << size_log2) < used) return;                 // cannot happen: DMAMEM lives in OCRAM
  arm_dcache_flush_delete((void *)kBase, 1UL << size_log2);
  SCB_MPU_RBAR = kBase | SCB_MPU_RBAR_REGION(kRegion) | SCB_MPU_RBAR_VALID;
  SCB_MPU_RASR = SCB_MPU_RASR_TEX(1)                     // normal memory, not cached
               | SCB_MPU_RASR_AP(3) | SCB_MPU_RASR_XN    // read/write, no execute
               | SCB_MPU_RASR_SIZE(size_log2 - 1) | SCB_MPU_RASR_ENABLE;
  asm volatile("dsb");
  asm volatile("isb");
}
