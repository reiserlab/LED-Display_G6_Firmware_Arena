// Host build of the file upload: src/FileUpload.cpp and src/SdManager.cpp themselves on a card in
// memory (arduino_stub/SD.h). It cuts the power, and lets the card fail, at every step of an upload
// that replaces a file, then starts again as after a restart. Run by tests/test_file_upload_host.py.
#include <cstdio>

#include "Arduino.h"
#include "SD.h"

static uint32_t now_ms = 1000;
uint32_t millis() { return now_ms; }
uint32_t micros() { return now_ms * 1000; }
Card disk;
SDClass SD;
HostSerial Serial;
int HostSerial::available() { return 0; }
int HostSerial::availableForWrite() { return 0; }
size_t HostSerial::write(const uint8_t *, size_t n) { return n; }
volatile bool g_dbg_on = false;

#include "SdManager.cpp"
#include "FileUpload.cpp"
namespace ArenaRows { uint8_t rows_ = 4, panels_ = 40, source_ = 0; }

static int failures = 0;
static std::string context;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAILED line %d: %s  %s\n", __LINE__, #cond, context.c_str()); ++failures; } } while (0)

using Bytes = std::vector<uint8_t>;
static const Bytes kOld(5000, 0x11), kNew(9000, 0x22), kOther(300, 0x33);
static uint32_t crc_of(const Bytes &b) { return G6::crc32_update(0xFFFFFFFFu, b.data(), b.size()) ^ 0xFFFFFFFFu; }

static void put(const char *path, const Bytes &b) { disk.files[path] = std::make_shared<Bytes>(b); }
static bool holds(const std::string &path, const Bytes &b) { return disk.files.count(path) && *disk.files[path] == b; }
static bool leftovers() {
  for (auto &f : disk.files) if (f.first.find(replaced_suffix) != std::string::npos) return true;
  return false;
}
static void fresh_card() {
  disk = Card();
  put("/patterns/a.pat", kOther); put("/patterns/b.pat", kOld); put("/patterns/c.pat", kOther);
  put("/firmware/panel.bin", kOld); put("/patterns/pattern.temp", kOld);
}
static uint8_t send(FileUpload &up, uint16_t target, const Bytes &b) {
  uint8_t err = up.begin(target, (uint32_t)b.size(), crc_of(b));
  for (size_t at = 0; !err && at < b.size(); at += 4096) err = up.chunk((uint32_t)at, b.data() + at, min(b.size() - at, (size_t)4096));
  uint32_t crc = 0;
  return err ? err : up.commit(crc);
}
struct Controller {   // what a start does
  SdManager sd;
  FileUpload up{sd};
  Controller() { sd.begin(); }
};
struct Target { uint16_t id; const char *path; };

// Replace the target's file with `cut_at` or the failing steps set, then restart. Returns whether
// the upload came as far as the first of these steps.
static bool replace(const Target &t, int cut_at, int fail_from = -1, int fail_to = -1) {
  fresh_card();
  Controller first;
  uint8_t err = 0;
  bool cut = false;
  disk.steps = 0; disk.cut_at = cut_at; disk.fail_from = fail_from; disk.fail_to = fail_to;
  try { err = send(first.up, t.id, kNew); } catch (PowerCut) { cut = true; }
  const bool reached = cut || (fail_from >= 0 && disk.steps > fail_from);
  disk.cut_at = disk.fail_from = disk.fail_to = -1;
  if (!cut && !reached) CHECK(err == 0 && holds(t.path, kNew) && !leftovers());
  if (!cut && err == 0) CHECK(holds(t.path, kNew));   // done is done
  if (!cut && t.id && t.id != 0xFF02) CHECK(first.sd.patternCount() == 3);

  Controller again;   // the restart
  CHECK(holds(t.path, kOld) || holds(t.path, kNew));
  CHECK(!leftovers());
  CHECK(again.sd.patternCount() == 3 && strcmp(again.sd.patternName(2), "b.pat") == 0 && strcmp(again.sd.patternOrigin(2), "b.pat") == 0);
  CHECK(holds("/patterns/a.pat", kOther) && holds("/patterns/c.pat", kOther));
  // Another file's upload afterward does not touch this one, and this one can be sent again.
  const Bytes now = *disk.files[t.path];
  CHECK(send(again.up, 1, kNew) == 0 && holds(t.path, now));
  CHECK(send(again.up, t.id, kNew) == 0 && holds(t.path, kNew) && !leftovers());
  return reached;
}

int main() {
  setvbuf(stdout, nullptr, _IONBF, 0);   // a crash must not take the failed checks with it
  int cuts = 0, faults = 0;
  for (const Target t : { Target{2, "/patterns/b.pat"}, Target{0xFF02, "/firmware/panel.bin"}, Target{0, "/patterns/pattern.temp"} }) {
    context = t.path;
    CHECK(!replace(t, -1));
    for (int step = 0;; ++step, ++cuts) {
      context = std::string(t.path) + ", power cut at step " + std::to_string(step);
      if (!replace(t, step)) break;
    }
    for (int len : { 1, 2, 100 })   // one step fails, two, or all from here on
      for (int step = 0;; ++step, ++faults) {
        context = std::string(t.path) + ", " + std::to_string(len) + " failed step(s) from " + std::to_string(step);
        if (!replace(t, -1, step, step + len - 1)) break;
      }
  }
  context = "after a failed way back, without a restart: the next upload to the same file";
  {
    fresh_card(); Controller c;
    disk.files["/patterns/b.pat.upload-old"] = disk.files["/patterns/b.pat"]; disk.files.erase("/patterns/b.pat");
    CHECK(send(c.up, 2, kNew) == 0 && holds("/patterns/b.pat", kNew) && !leftovers());
  }
  context = "a commit sent again, and a repeated chunk with other bytes";
  {
    fresh_card(); Controller c; uint32_t crc = 0;
    CHECK(c.up.commit(crc) == CE_NO_UPLOAD);
    CHECK(send(c.up, 2, kNew) == 0 && c.up.commit(crc) == 0 && crc == crc_of(kNew) && holds("/patterns/b.pat", kNew));
    CHECK(c.up.chunk(0, kNew.data(), 10) == CE_NO_UPLOAD);
    c.up.cancel(); CHECK(c.up.commit(crc) == CE_NO_UPLOAD);
    CHECK(send(c.up, 2, kOld) == 0 && c.up.begin(2, 300, crc_of(kOther)) == 0);
    CHECK(c.up.chunk(0, kOther.data(), 300) == 0 && c.up.chunk(0, kOld.data(), 300) == 0 && c.up.nextOffset() == 300);
    CHECK(c.up.commit(crc) == 0 && holds("/patterns/b.pat", kOther));
    CHECK(c.up.begin(2, 300, crc_of(kNew)) == 0 && c.up.commit(crc) == CE_FRAME_CRC && c.up.commit(crc) == CE_NO_UPLOAD);
    CHECK(c.up.begin(9, 300, 0) == 1 && c.up.commit(crc) == CE_NO_UPLOAD);
  }
  context = "a file of the user's with a similar name stays";
  { fresh_card(); put("/patterns/b.pat.old", kOther); Controller c; CHECK(holds("/patterns/b.pat.old", kOther)); }
  if (failures == 0) std::printf("ok %d cuts %d faults\n", cuts, faults);
  return failures ? 1 : 0;
}
