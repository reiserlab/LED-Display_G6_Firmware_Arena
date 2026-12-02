// Bench-only test image for DIO3/DIO4 on the arena_10-14 (and 10-10 v2). NOT the arena firmware.
// DIO3 data = D41, DIO4 data = D39, shared DIR = D40 (LOW: BNC -> Teensy, HIGH: Teensy -> BNC).
// Also holds the DIO1/DIO2 DIR pins (D36, D34) LOW so those BNCs stay inputs.
// USB serial, one-letter commands, one reply line each:
//   ?  identify      I  input mode      O  output mode (both data pins LOW first)
//   R  read D41 D39  A0/A1 set D41 (DIO3)   B0/B1 set D39 (DIO4)
#include <Arduino.h>

static const uint8_t PIN_DIO3 = 41, PIN_DIO4 = 39, PIN_DIR34 = 40, PIN_DIR1 = 36, PIN_DIR2 = 34;
static bool outputMode = false;

static void toInput() {
  digitalWriteFast(PIN_DIR34, LOW);          // shifters now drive the Teensy side
  pinMode(PIN_DIO3, INPUT);
  pinMode(PIN_DIO4, INPUT);
  outputMode = false;
}

static void toOutput() {
  pinMode(PIN_DIO3, INPUT);                  // make sure the Teensy is not driving
  pinMode(PIN_DIO4, INPUT);
  digitalWriteFast(PIN_DIR34, HIGH);         // shifters now listen on the Teensy side
  digitalWriteFast(PIN_DIO3, LOW);
  digitalWriteFast(PIN_DIO4, LOW);
  pinMode(PIN_DIO3, OUTPUT);
  pinMode(PIN_DIO4, OUTPUT);
  outputMode = true;
}

static void report(const char* tag) {
  Serial.printf("%s mode=%s D41=%d D39=%d\n", tag, outputMode ? "out" : "in",
                digitalReadFast(PIN_DIO3), digitalReadFast(PIN_DIO4));
}

void setup() {
  for (uint8_t p : {PIN_DIR34, PIN_DIR1, PIN_DIR2}) {
    digitalWrite(p, LOW);
    pinMode(p, OUTPUT);
  }
  toInput();
  pinMode(LED_BUILTIN, OUTPUT);
  Serial.begin(115200);
}

void loop() {
  digitalWriteFast(LED_BUILTIN, (millis() / 150) & 1);   // fast blink marks the bench image
  if (!Serial.available()) return;
  int c = Serial.read();
  if (c == '?') { Serial.println("DIO34-BENCH v1"); }
  else if (c == 'I') { toInput(); report("I"); }
  else if (c == 'O') { toOutput(); report("O"); }
  else if (c == 'R') { report("R"); }
  else if (c == 'A' || c == 'B') {
    while (!Serial.available()) {}
    int v = Serial.read() == '1';
    if (!outputMode) { Serial.println("ERR not in output mode"); return; }
    digitalWriteFast(c == 'A' ? PIN_DIO3 : PIN_DIO4, v);
    report(c == 'A' ? "A" : "B");
  }
}
