// What is connected to the simulated controller: panels, cables, input levels, supply
// current, panel firmware on the card. Set by the lines of one settings file (world.txt).
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string>

struct Kept;
namespace World {
// One line of a settings file. Returns "" or what is wrong with it. Works before the
// start and while the controller runs. `rows` and `card` are for the start only: they are
// handled in arena_sim.cpp.
std::string set(const std::string &line);

// A transaction on a panel bus (0 or 1) while chip select `cs` is low; rx may be null.
void released(uint8_t cs);                    // the chip select of a pair of panels goes back up
void transfer(uint8_t bus, uint8_t cs, const uint8_t *tx, uint8_t *rx, size_t n);

float analogMv(int input);         // input 0 or 1 (Analog In 1, 2)
bool  analogSet(int input);        // something is connected to it
int   digitalLevel(int port);      // the level that arrives at port 0..3: 0 or 1
float supplyMa();
void  kept(Kept &k, bool power);   // kept.h; `power`: the power was off, so the panels start over
std::string json();                // the panels and connections as they are now
}

// From arena_sim.cpp.
uint64_t simNowUs();
int      simDriven(int port);      // the level the controller drives on port 0..3, or -1
float    simAnalogOutMv();
void     simCardWrite(const char *path, const std::string &bytes);
