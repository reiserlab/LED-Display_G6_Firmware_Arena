// Stand-in for the Teensy core: only what the command-side firmware files use.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>
#include <math.h>
#include <stdarg.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <vector>
// Every system header that src/ or sim/ uses before the #undef lines of arena_sim.cpp and world.cpp is
// listed above: the macros at the end of this file would break those of Linux, which use __asm__.
using std::min; using std::max;
typedef bool boolean; typedef uint8_t byte;
#define HIGH 1
#define LOW 0
#define INPUT 0
#define OUTPUT 1
#define INPUT_PULLUP 2
#define INPUT_PULLDOWN 3
#define INPUT_DISABLE 5
#define RISING 3
#define FALLING 2
#define CHANGE 4
#define DEC 10
#define HEX 16
#define FASTRUN
#define FLASHMEM
#define DMAMEM
#define EXTMEM
#define PROGMEM
#define F(x) (x)
#define constrain(a,l,h) ((a)<(l)?(l):((a)>(h)?(h):(a)))
#define LED_BUILTIN 13
#define A0 14
extern "C" uint32_t millis(); extern "C" uint32_t micros();
void delay(uint32_t); void delayMicroseconds(uint32_t); void delayNanoseconds(uint32_t); void yield();
void pinMode(uint8_t,uint8_t); void digitalWrite(uint8_t,uint8_t); uint8_t digitalRead(uint8_t);
void digitalWriteFast(uint8_t,uint8_t); uint8_t digitalReadFast(uint8_t); void digitalToggleFast(uint8_t);
int analogRead(uint8_t); void analogReadResolution(unsigned); void analogReadAveraging(unsigned); void analogWrite(uint8_t,int); void analogWriteFrequency(uint8_t,float); void analogWriteResolution(unsigned);
inline void __disable_irq(){} inline void __enable_irq(){}
inline void noInterrupts(){} inline void interrupts(){}
void attachInterrupt(uint8_t, void(*)(), int); void detachInterrupt(uint8_t);
extern uint32_t F_CPU_ACTUAL; extern volatile uint32_t SRC_SRSR;
// The reset register: the value that restarts the chip (arena_sim.cpp).
struct ResetRegister { void operator=(uint32_t x); }; extern ResetRegister SCB_AIRCR;
// The end of the OCRAM, which a reset does not clear: what the firmware has at a fixed address there (build.py).
uint8_t *simRam(uint32_t address);
#ifndef F_CPU
#define F_CPU 600000000
#endif
void arm_dcache_flush(void*,uint32_t); void arm_dcache_delete(void*,uint32_t); void arm_dcache_flush_delete(void*,uint32_t);
struct Print { virtual ~Print()=default; virtual size_t write(uint8_t){return 1;} virtual size_t write(const uint8_t*b,size_t n){for(size_t i=0;i<n;i++)write(b[i]);return n;}
 size_t print(const char*s){return write((const uint8_t*)s,strlen(s));} size_t print(char*s){return print((const char*)s);} template<class T> size_t print(T){return 0;} template<class T> size_t print(T,int){return 0;}
 template<class T> size_t println(T v){return print(v)+println();} template<class T> size_t println(T v,int){return print(v)+println();} size_t println(){return print("\r\n");}
 int printf(const char*f,...){char b[512];va_list a;va_start(a,f);int n=vsnprintf(b,sizeof b,f,a);va_end(a);print(b);return n;} };
struct Stream: Print { virtual int available(){return 0;} virtual int read(){return -1;} virtual int peek(){return -1;} size_t readBytes(char*,size_t){return 0;} size_t readBytes(uint8_t*,size_t){return 0;} void setTimeout(unsigned){} void flush(){} int availableForWrite(){return 4096;} };
// Live mode (arena_sim.cpp): takes in what the host sent; room left for replies.
void simUsbPoll(); int simUsbRoom();
struct usb_serial_class: Stream { std::deque<uint8_t> rx, tx; int available()override{if(rx.empty())simUsbPoll();return rx.size();} int availableForWrite(){return simUsbRoom();} int read()override{if(rx.empty())return -1;int c=rx.front();rx.pop_front();return c;} size_t readBytes(char*b,size_t n){size_t i=0;for(;i<n&&rx.size();i++)b[i]=read();return i;} size_t readBytes(uint8_t*b,size_t n){return readBytes((char*)b,n);} size_t write(uint8_t c)override{tx.push_back(c);return 1;} size_t write(const uint8_t*p,size_t n)override{for(size_t i=0;i<n;i++)tx.push_back(p[i]);return n;} void begin(long){} operator bool(){return true;} bool dtr(){return true;} void send_now(){} };
extern usb_serial_class Serial;
struct elapsedMillis { uint32_t t; elapsedMillis(uint32_t v=0){t=millis()-v;} operator uint32_t()const{return millis()-t;} elapsedMillis&operator=(uint32_t v){t=millis()-v;return *this;} };
struct elapsedMicros { uint32_t t; elapsedMicros(uint32_t v=0){t=micros()-v;} operator uint32_t()const{return micros()-t;} elapsedMicros&operator=(uint32_t v){t=micros()-v;return *this;} };
// Timer interrupts: run by the virtual clock (arena_sim.cpp).
struct IntervalTimer { void(*fn)()=nullptr; double period_us=0, next_us=0; bool begin(void(*f)(),double us); void update(double us){period_us=us;} void end(){fn=nullptr;} void priority(uint8_t){} };
struct String { const char*s=""; String(const char*c=""):s(c){} const char*c_str()const{return s;} size_t length()const{return strlen(s);} };

#define IOMUXC_PAD_DSE(x) 0
#define IOMUXC_PAD_PKE 0
#define IOMUXC_PAD_PUE 0
#define IOMUXC_PAD_PUS(x) 0
#define IOMUXC_PAD_HYS 0
struct PinInfo{volatile uint32_t*pad;}; extern PinInfo digital_pin_to_info_PGM[64];
// Causes of a reset: bits of SRC_SRSR.
#define SRC_SRSR_IPP_RESET_B 0x01         // power-on
#define SRC_SRSR_LOCKUP_SYSRESETREQ 0x02  // by software
#define SRC_SRSR_WDOG3_RST_B 0x80         // the watchdog

// The watchdog, WDOG3 (arena_sim.cpp).
struct WatchdogCount { operator uint32_t() const; void operator=(uint32_t x); };
struct WatchdogControl { uint32_t v = 0x2520; operator uint32_t() const { return v; } void operator=(uint32_t x); };
extern WatchdogCount WDOG3_CNT; extern WatchdogControl WDOG3_CS; extern volatile uint32_t WDOG3_TOVAL, WDOG3_WIN, CCM_CCGR5;
#define CCM_CCGR5_WDOG3(x) ((x) << 4)
#define WDOG_CS_UPDATE 0x0020u
#define WDOG_CS_INT 0x0040u
#define WDOG_CS_EN 0x0080u
#define WDOG_CS_CLK(x) ((uint32_t)(x) << 8)
#define WDOG_CS_RCS 0x0400u
#define WDOG_CS_PRES 0x1000u
#define WDOG_CS_CMD32EN 0x2000u
struct arm_fault_info_struct { uint32_t len, ipsr, cfsr, hfsr, mmfar, bfar, ret, xpsr; float temp; uint32_t time, crc; };   // of the Teensy core

// Registers that DioPair.cpp and Metronome.cpp use (arena_sim.cpp).
uint32_t simCycles();
#define ARM_DWT_CYCCNT simCycles()
extern volatile uint32_t ADC1_CFG, ADC2_CFG, ADC1_HC0, ADC2_HC0, ADC1_HS, ADC2_HS, ADC1_R0, ADC2_R0;
#define ADC_CFG_AVGS(x) ((x) << 14)
#define ADC_HS_COCO0 1u
struct GptStatus { uint32_t v = 0; operator uint32_t() const { return v; } void operator=(uint32_t x) { v &= ~x; } };   // write 1 to clear
struct GptCompare { uint32_t v = 0; void operator=(uint32_t x); };   // a write restarts the count
extern GptStatus GPT1_SR; extern GptCompare GPT1_OCR1;
extern volatile uint32_t GPT1_CR, GPT1_IR, GPT1_PR, GPT1_OCR2, GPT1_OCR3, CCM_CCGR1;
uint32_t simGptCount();
#define GPT1_CNT simGptCount()
#define GPT_CR_EN 1u
#define GPT_CR_ENMOD 2u
#define GPT_CR_CLKSRC(x) ((x) << 6)
#define GPT_CR_SWR 0u   // a reset ends at once
#define GPT_SR_OF1 1u
#define GPT_IR_OF1IE 1u
#define GPT_IR_OF2IE 2u
#define GPT_IR_OF3IE 4u
#define CCM_CCGR_ON 3
#define CCM_CCGR1_GPT1_BUS(x) 0u
#define CCM_CCGR1_GPT1_SERIAL(x) 0u
enum IRQ_NUMBER_t { IRQ_DMA_CH0 = 0, IRQ_DMA_CH15 = 15, IRQ_LPSPI3 = 34, IRQ_LPSPI4 = 35, IRQ_RTWDOG = 93, IRQ_GPT1 = 100, IRQ_SDHC1 = 110, IRQ_USB1 = 113, IRQ_ENET = 114, IRQ_PIT = 122 };
extern void (*_VectorsRam[])();
void attachInterruptVector(IRQ_NUMBER_t, void (*)());
#define NVIC_SET_PRIORITY(irq, p) ((void)0)
#define NVIC_GET_PRIORITY(irq) 128u
#define NVIC_ENABLE_IRQ(irq) ((void)0)
#define NVIC_DISABLE_IRQ(irq) ((void)0)
#define digitalPinToInterrupt(p) (p)

// The firmware's few inline ARM instructions (barriers, interrupt masks) compile
// to nothing: `volatile` followed by a parenthesis occurs only there.
#define volatile(...)
#define __asm__
#define asm
