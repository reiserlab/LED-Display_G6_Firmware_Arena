// What stays when the simulated controller restarts, as one block of bytes. The firmware and everything else here then
// start from nothing, as the chip does: what is not listed in a kept() function (arena_sim.cpp, world.cpp, usb_c.cpp)
// is gone. One function both writes and reads, so the two cannot differ.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <string>
#include <type_traits>

struct Kept {
  std::string bytes;                         // what is written
  const char *from = nullptr;                // what is read
  size_t size = 0, at = 0;
  const bool reading;
  Kept() : reading(false) {}
  Kept(const char *p, size_t n) : from(p), size(n), reading(true) {}
  void must(bool ok) { if (!ok) { fprintf(stderr, "arena-sim: what was kept over the restart cannot be read\n"); abort(); } }
  void raw(void *p, size_t n) {
    if (!reading) { bytes.append((const char *)p, n); return; }
    must(n <= size - at);
    memcpy(p, from + at, n);
    at += n;
  }
  template <class T> void plain(T &x) {
    static_assert(std::is_trivially_copyable<T>::value, "only plain data can be kept as it is");
    if (sizeof x) raw((void *)&x, sizeof x);
  }
  // A string, vector or deque of plain data.
  template <class C> void list(C &c) {
    uint32_t n = (uint32_t)c.size();
    plain(n);
    if (reading) { must(n <= (size - at) / sizeof(c[0])); c.resize(n); }
    if (n) all(c, 0);
  }
  template <class C> auto all(C &c, int) -> decltype((void)c.data()) {   // in one piece: a card has many MB
    static_assert(std::is_trivially_copyable<typename C::value_type>::value, "only plain data can be kept as it is");
    raw((void *)c.data(), c.size() * sizeof(c[0]));
  }
  template <class C> void all(C &c, long) { for (auto &x : c) plain(x); }
  // A map from names.
  template <class M, class F> void names(M &m, F value) {
    uint32_t n = (uint32_t)m.size();
    plain(n);
    if (!reading) { for (auto &x : m) { std::string name = x.first; list(name); value(x.second); } return; }
    m.clear();
    while (n--) { std::string name; list(name); value(m[name]); }
  }
};
