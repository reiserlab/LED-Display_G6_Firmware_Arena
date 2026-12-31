#pragma once
// Stand-in for the Teensy SD library and SdFat, for tests/host/file_upload_host_test.cpp: a card
// in memory. Only what src/SdManager.* and src/FileUpload.* use.
//
// Every operation that changes the card is one step. disk.cut_at = n: the power goes at step n,
// before it does anything (an exception, up to the test). disk.fail_from..fail_to: these steps
// change nothing and report a failure.
//
// A rename is SdFat's: the new name with nothing in it, then the data under both names, then the old
// name goes. Deleting one of two names frees the data of both, as on the card.
//
// Not modeled: a cut inside a step (a half-written directory entry, half the FAT), and data that
// the card said it stored and did not.
#include <Arduino.h>
#include <map>
#include <memory>
#include <string>
#include <vector>

#define O_RDONLY 0
#define O_RDWR 2
#define O_CREAT 0x10
#define FILE_READ 0
#define FILE_WRITE 1
#define BUILTIN_SDCARD 254
#define FLASHMEM

struct PowerCut {};
using Blob = std::shared_ptr<std::vector<uint8_t>>;
struct Card {
  std::map<std::string, Blob> files;
  int steps = 0, cut_at = -1, fail_from = -1, fail_to = -1;
  bool step() {   // false: this one fails
    const int n = steps++;
    if (n == cut_at) throw PowerCut();
    return n < fail_from || n > fail_to;
  }
};
extern Card disk;

struct FsFile {
  Blob data; std::string path; size_t at = 0; bool open_ = false, is_dir = false;
  std::vector<std::string> kids; size_t kid = 0;
  explicit operator bool() const { return open_; }
  bool isDirectory() const { return is_dir; }
  const char *name() const { return path.c_str() + path.rfind('/') + 1; }
  FsFile openNextFile();
  size_t write(const void *p, size_t n) {
    if (!open_ || !disk.step()) return 0;
    if (data->size() < at + n) data->resize(at + n);
    memcpy(data->data() + at, p, n);
    at += n;
    return n;
  }
  size_t print(const char *s) { return write(s, strlen(s)); }
  size_t read(void *p, size_t n) {
    if (!data || at >= data->size()) return 0;
    n = min(n, data->size() - at);
    memcpy(p, data->data() + at, n);
    at += n;
    return n;
  }
  bool sync() { return open_ && disk.step(); }
  bool close() { const bool was = open_; open_ = false; return was && (is_dir || disk.step()); }
  bool seek(uint64_t to) { at = (size_t)to; return true; }
  bool seekSet(uint64_t to) { return seek(to); }
  uint64_t size() const { return data ? data->size() : 0; }
  uint64_t fileSize() const { return size(); }
  uint32_t firstSector() const { return size() ? (uint32_t)((uintptr_t)data.get() >> 4) : 0; }
  bool contiguousRange(uint32_t *, uint32_t *) { return true; }
};
using File = FsFile;

struct cid_t { uint8_t b[16]; };
struct csd_t { uint8_t b[16]; };
inline uint32_t sdCardCapacity(const csd_t *) { return 0; }
struct SdCard {
  uint8_t errorCode() { return 0; }
  uint32_t errorData() { return 0; }
  uint8_t type() { return 3; }
  bool readCID(cid_t *) { return false; }
  bool readCSD(csd_t *) { return false; }
};
struct FsVolume {
  uint8_t fatType() { return 32; }
  uint32_t sectorsPerCluster() { return 64; }
  uint32_t bytesPerCluster() { return 32768; }
};
struct SdFs {
  SdCard card_; FsVolume vol_;
  SdCard *card() { return &card_; }
  FsVolume *vol() { return &vol_; }
  FsFile open(const char *path, int mode);
};
struct SDClass {
  SdFs sdfs;
  bool begin(uint8_t) { return true; }
  File open(const char *path, int mode = FILE_READ) { return sdfs.open(path, mode == FILE_WRITE ? O_RDWR | O_CREAT : O_RDONLY); }
  bool exists(const char *path) { return disk.files.count(path) != 0; }
  bool mkdir(const char *) { return true; }
  bool remove(const char *path) {
    if (!exists(path) || !disk.step()) return false;
    disk.files[path]->clear();
    return disk.files.erase(path) == 1;
  }
  bool rename(const char *from, const char *to) {
    if (!exists(from) || exists(to) || !disk.step()) return false;
    disk.files[to] = std::make_shared<std::vector<uint8_t>>();
    if (!disk.step()) return false;
    disk.files[to] = disk.files[from];
    if (!disk.step()) return false;
    disk.files.erase(from);
    return true;
  }
  bool format(int, char, Print &) { disk.files.clear(); return true; }
};
extern SDClass SD;

inline FsFile SdFs::open(const char *path, int mode) {
  FsFile f;
  f.path = path;
  const std::string dir = f.path == "/" ? f.path : f.path + "/";
  auto it = disk.files.find(f.path);
  if (it == disk.files.end() && (mode & O_CREAT)) {
    if (!disk.step()) return f;
    it = disk.files.emplace(f.path, std::make_shared<std::vector<uint8_t>>()).first;
  }
  if (it != disk.files.end()) { f.data = it->second; f.open_ = true; return f; }
  for (auto &x : disk.files)
    if (x.first.compare(0, dir.size(), dir) == 0 && x.first.find('/', dir.size()) == std::string::npos) f.kids.push_back(x.first);
  f.open_ = f.is_dir = !f.kids.empty();
  return f;
}
inline FsFile FsFile::openNextFile() { return kid < kids.size() ? SD.sdfs.open(kids[kid++].c_str(), O_RDONLY) : FsFile(); }
