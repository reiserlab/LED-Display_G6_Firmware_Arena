// The panels, cables and supply of the simulated arena. See world.h; world.txt shows the
// settings. TRIAL (LAB-399).
//
// The panel model answers as the panel firmware does on the SPI bus: the confirmation of
// the previous message (PanelReply.h), the temperature in its tail (PanelTail.h), the
// window tables and the identity (G6PanelProtocol.h), and the two firmware-check messages
// (IspController.cpp). It does not model the panel's own timing, the scan of the LEDs,
// a firmware update, or pattern frames stored in the panel.
#include "world.h"
#include "ArenaConfig.h"
#include "Crc.h"
#include "G6PanelProtocol.h"
#include "IspController.h"
#include "PanelTail.h"
#include "constants.h"
#undef volatile   // as in arena_sim.cpp
#undef __asm__
#undef asm
#include <array>
#include <cmath>
#include <cstring>
#include <map>
#include <sstream>
#include <vector>

namespace World {
namespace {
using Table = std::array<uint16_t, 4>;
constexpr int kPanels = AC::constants::panel_count_per_frame;
constexpr Table kV05 = {7700, 9900, 16100, 11300};
constexpr uint32_t kFlashUs = 200000;        // a panel is deaf this long while it stores a table
constexpr uint32_t kFrameHoldUs = 20000;     // a one-shot frame that is not repeated goes dark

struct Stored { bool valid = false; uint8_t mode = 0; Table w{}; };
struct Panel {
  bool present = false;
  uint32_t fw = 0x0B0B0005;
  float temp = 31;
  uint8_t mode = 1;                          // 1 = counted scan with the window table
  Table build = kV05, now = kV05;
  Stored std_;                               // the stored standard table
  bool trig_set = false; uint8_t trig_edge = 0; Table trig{};
  Stored trig_stored;                        // .mode holds the edge flags
  bool label = false; uint8_t label_[8] = {};
  std::vector<uint8_t> reply;                // what the next transaction clocks out
  uint64_t deaf_until = 0;
  uint32_t nonce = 0;
  // the last frame
  uint8_t cmd = 0, range = 0; float lit = 0; uint32_t crc = 0, frames = 0, rejected = 0; uint64_t at = 0;
  uint32_t tails = 0;
  uint64_t held_until = 0;                   // one LED is held on (LED scan)
  std::map<std::string, int> faults;         // name -> how many times more; below 0: always
  bool fault(const char *name) {
    auto i = faults.find(name);
    if (i == faults.end() || i->second == 0) return false;
    if (i->second > 0) --i->second;
    return true;
  }
};
struct Analog { bool set = false, ao = false; float mv = 0, gain = 1; };
constexpr int kAo = 4;                       // Analog Out in `wire`, after the four digital ports
struct State {                               // everything a setting can change, except the card
Panel panel[kPanels];
Analog analog[2];
bool wire[5][5] = {};                        // a cable between two ports
float dio_high_mv = 2000;                    // a digital input reads high from here on
int fixed_level[4] = {0, 0, 0, 0};
float supply[3] = {0, 0, 0};                 // mA: controller, panels that show frames, each panel with all LEDs at range 0
float led_ma = 0;                            // one LED held on; 0: panels without that command
float noise_mv = 0;
} st;
auto &panel = st.panel; auto &analog = st.analog; auto &wire = st.wire; auto &fixed_level = st.fixed_level;
auto &supply = st.supply; auto &led_ma = st.led_ma; auto &noise_mv = st.noise_mv; auto &dio_high_mv = st.dio_high_mv;

uint16_t u16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
uint32_t u32(const uint8_t *p) { return u16(p) | (uint32_t)u16(p + 2) << 16; }
void put16(std::vector<uint8_t> &v, uint16_t x) { v.push_back((uint8_t)x); v.push_back((uint8_t)(x >> 8)); }
void putTable(std::vector<uint8_t> &v, const Table &t) { for (uint16_t x : t) put16(v, x); }
Table table(const uint8_t *p) { return {u16(p), u16(p + 2), u16(p + 4), u16(p + 6)}; }
Table trigNow(const Panel &p) {
  if (p.trig_set) return p.trig;
  Table t; for (int i = 0; i < 4; ++i) t[i] = (uint16_t)((p.now[i] + 1) / 3);
  return t;
}
void withCrc(Panel &p, std::vector<uint8_t> v) { v.push_back(G6::crc8_autosar(v.data(), v.size())); p.reply = v; }

// Confirms the message (3 bytes) and adds the temperature: at most 10 times a second in
// the firmware; here in every 4th reply.
void confirm(Panel &p, const uint8_t *m, size_t n) {
  std::vector<uint8_t> v(m, m + n);
  v[0] &= 0x7F;
  const uint8_t head = v[0], chk = G6::crc8_autosar(v.data(), n);
  const uint8_t ones = (uint8_t)(__builtin_popcount(head) + __builtin_popcount(m[1]) + __builtin_popcount(chk));
  uint16_t tail = 0;
  if (++p.tails % 4 == 0) {
    const uint16_t t = (uint16_t)std::max(0.f, std::min(1022.f, p.temp * 10 + 0.5f));
    tail = (uint16_t)(0x8000u | t << 5);
    tail |= (uint16_t)(PanelTail::crc3((uint16_t)(tail >> 5)) << 2);
  }
  p.reply = {(uint8_t)(head | (ones & 1) << 7), m[1], chk, (uint8_t)(tail >> 8), (uint8_t)tail};
}

void page(Panel &p, uint8_t n) {
  std::vector<uint8_t> v = {0};              // the panel's status
  if (n == G6::bank_page_trig) {
    const bool same = p.trig_set && p.trig_stored.valid && p.trig == p.trig_stored.w && p.trig_edge == p.trig_stored.mode;
    v.insert(v.end(), {G6::trig_reply_format, (uint8_t)(1 | p.trig_stored.valid << 1 | same << 2 | !p.trig_set << 3), p.trig_edge});
    putTable(v, trigNow(p));
    v.push_back(p.trig_stored.valid ? p.trig_stored.mode : 0xFF);
    putTable(v, p.trig_stored.w);
  } else if (n == G6::bank_page_identity) {
    const uint8_t i = (uint8_t)(&p - panel);
    v.insert(v.end(), {G6::identity_reply_format, (uint8_t)(1 | p.label << 1)});
    v.insert(v.end(), {0xE6, 0x61, 0x38, 0x52, 0x83, 0x00, (uint8_t)((i + 1) * 37), (uint8_t)(i + 1)});   // the chip's number
    v.insert(v.end(), p.label_, p.label_ + 8);
    std::vector<uint8_t> set = {p.mode};      // the configuration checksum (tests/panel_identity_codec.py)
    putTable(set, p.now);
    set.push_back(p.trig_set);
    putTable(set, trigNow(p));
    put16(v, G6::crc16_ccitt_false(set.data(), set.size()));
  } else {
    const bool same = p.std_.valid && p.now == p.std_.w && p.mode == p.std_.mode;
    v.insert(v.end(), {G6::bank_reply_format, (uint8_t)(1 | p.std_.valid << 1 | same << 2 | (p.now == p.build && p.mode == 1) << 3), p.mode});
    putTable(v, p.now);
    v.push_back(p.std_.valid ? p.std_.mode : 0xFF);
    putTable(v, p.std_.w);
  }
  withCrc(p, v);
}

bool validTable(const Table &t) {
  uint32_t sum = 0;
  for (uint16_t w : t) { if (w > G6::bank_window_max_ns) return false; sum += w; }
  return sum <= G6::bank_window_total_max_ns;
}

void message(Panel &p, const uint8_t *m, size_t n) {
  const uint8_t version = m[0] & 0x7F, cmd = m[1];
  if (!G6::validate_parity(m, n)) { ++p.rejected; return; }
  p.held_until = 0;                          // any message ends a hold
  if (version == G6::header_version_v3 && cmd == 0x04 && n == 5 && led_ma > 0) {   // hold one LED: row, column, time in 10 ms
    if (m[2] < 20 && m[3] < 20) p.held_until = simNowUs() + m[4] * 10000ull;
    p.cmd = 0;
    confirm(p, m, n);
    return;
  }
  if (version == G6::header_version_v1 && cmd == 0x01) { confirm(p, m, n); return; }   // communication check
  if (version == G6::header_version_v1 && ((n == G6::block_byte_count_gs2 && (cmd & 0xFC) == G6::cmd_disp_2lvl_oneshot) ||
                                           (n == G6::block_byte_count_gs16 && (cmd & 0xFC) == G6::cmd_disp_16lvl_oneshot))) {
    const bool gray = n == G6::block_byte_count_gs16;
    uint32_t sum = 0;
    for (size_t i = 2; i < n - 1; ++i) sum += gray ? (m[i] >> 4) + (m[i] & 15) : __builtin_popcount(m[i]);
    p.lit = sum / (gray ? 6000.f : 400.f);
    p.cmd = cmd; p.range = m[n - 1]; p.at = simNowUs(); ++p.frames;
    p.crc = G6::crc32_update(0xFFFFFFFFu, m + 2, n - 3) ^ 0xFFFFFFFFu;
    confirm(p, m, n);
    return;
  }
  if (version == G6::header_version_v3 && n == G6::block_byte_count_panel_diag) {
    if (cmd == G6::cmd_panel_get_bank_windows) { if (!p.fault("no-table")) page(p, m[2]); return; }
    if (cmd == G6::cmd_panel_diag) {         // the temperature (0.1 C), twice; every error count is 0
      std::vector<uint8_t> v = {0, 1};
      const uint32_t t = (uint16_t)(int16_t)std::lround(p.temp * 10);   // signed in the record
      for (uint32_t x : {t, t, std::min(p.frames, 65535u), p.frames, p.frames >> 16}) put16(v, (uint16_t)x);
      v.resize(21, 0);
      withCrc(p, v);
      return;
    }
  }
  if (version == G6::header_version_v3 && n == G6::block_byte_count_set_bank_windows) {
    const uint8_t action = m[2];
    const size_t from = cmd == G6::cmd_panel_set_bank_windows ? 2 : 1;
    if (action <= 2 && G6::crc8_autosar(m + from, 12 - from) == m[12]) {
      const Table t = table(m + 4);
      const bool kept = p.fault("keeps-table");
      bool done = true;
      if (kept) {}
      else if (cmd == G6::cmd_panel_set_bank_windows && action == G6::bank_action_erase) { p.std_ = Stored(); p.now = p.build; p.mode = 1; }
      else if (cmd == G6::cmd_panel_set_bank_windows && validTable(t) && m[3] <= 1) {
        p.now = t; p.mode = m[3];
        if (action == G6::bank_action_store) p.std_ = {true, p.mode, t};
      }
      else if (cmd == G6::cmd_panel_set_trig_windows && action == G6::bank_action_erase) { p.trig_stored = Stored(); p.trig_set = false; p.trig_edge = 0; }
      else if (cmd == G6::cmd_panel_set_trig_windows && validTable(t) && !(m[3] & ~G6::trig_edge_flags_mask)) {
        p.trig = t; p.trig_set = true; p.trig_edge = m[3];
        if (action == G6::bank_action_store) p.trig_stored = {true, m[3], t};
      }
      else if (cmd == G6::cmd_panel_set_info && action != 0) { p.label = action == 1; for (int i = 0; i < 8; ++i) p.label_[i] = p.label ? m[4 + i] : 0; }
      else done = false;
      if (done) {
        if (action) p.deaf_until = simNowUs() + kFlashUs;
        confirm(p, m, n);
        return;
      }
    }
  }
  if (version == G6::header_version_v1 && cmd == AC::ISP_ENTER && n == 22) {
    p.nonce = 0x5A000000u + (uint32_t)(&p - panel);
    std::vector<uint8_t> v = {0};
    for (int i = 0; i < 4; ++i) v.push_back((uint8_t)(p.nonce >> 8 * i));
    v.resize(18, 0);
    withCrc(p, v);
    return;
  }
  if (version == G6::header_version_v1 && cmd == AC::ISP_VERIFY_CRC && n == 16 && u32(m + 8) == p.nonce) {
    std::vector<uint8_t> v = {(uint8_t)(u32(m + 12) == p.fw ? 0 : 1)};
    for (int i = 0; i < 4; ++i) v.push_back((uint8_t)(p.fw >> 8 * i));
    withCrc(p, v);
    return;
  }
  ++p.rejected;
}

// The light of one panel now, 0 to 1 (1 = every LED at full level, range 0). A triggered
// pattern is dark: no trigger is modeled.
float light(const Panel &p) {
  const uint8_t mode = p.cmd & 3;
  if (!p.present || !p.cmd || p.range > G6::range_max || mode == 2) return 0;
  if (mode == 0 && simNowUs() - p.at > kFrameHoldUs) return 0;
  return p.lit / (1 << p.range);
}

// "all", "3", "1-10", "1-4,9"
bool panelList(const std::string &s, std::vector<int> &out) {
  if (s == "all") { for (int i = 0; i < kPanels; ++i) out.push_back(i); return true; }
  std::istringstream is(s);
  for (std::string part; std::getline(is, part, ',');) {
    int a = 0, b = 0; char c = 0;
    if (part.size() > 7) return false;
    const int n = std::sscanf(part.c_str(), "%d-%d%c", &a, &b, &c);
    if (n == 1 && part.find_first_not_of("0123456789") == std::string::npos) b = a;
    else if (n != 2) return false;
    if (a < 1 || b < a || b > kPanels) return false;
    for (int i = a; i <= b; ++i) out.push_back(i - 1);
  }
  return !out.empty();
}
int port(const std::string &s) { return s.size() == 4 && s.compare(0, 3, "dio") == 0 && s[3] >= '1' && s[3] <= '4' ? s[3] - '1' : -1; }
int analogPort(const std::string &s) { return s == "ai1" ? 0 : s == "ai2" ? 1 : -1; }
bool number(std::istream &is, float &v) { return is >> v && std::isfinite(v) && std::fabs(v) <= 1e5f; }

// The firmware file on the card that the panels are compared with: only its footer counts.
void reference(uint32_t crc) {
  constexpr uint32_t n = 81920;
  std::string b(n + AC::constants::firmware_footer_byte_count, '\0');
  std::memcpy(&b[n], "G6PANFW", 7);
  std::memcpy(&b[n + 24], &crc, 4);
  std::memcpy(&b[n + 28], &n, 4);
  simCardWrite(AC::constants::firmware_path, b);
}
}  // namespace

static std::string apply(const std::string &line) {
  std::istringstream is(line.substr(0, line.find('#')));
  std::string word, a, b;
  if (!(is >> word)) return "";
  const std::string bad = "not understood: " + line;
  if (word == "panel" || word == "fault") {
    std::vector<int> list;
    if (!(is >> a) || !panelList(a, list)) return "which panels? (all, 3, 1-10 or 1-4,9; at most " + std::to_string(kPanels) + "): " + line;
    if (!(is >> b)) return bad;
    if (word == "fault") {
      if (b != "none" && b != "no-table" && b != "keeps-table") return bad;
      int count = -1;
      std::string many;
      if (is >> many) {
        if (many.size() > 6 || many.find_first_not_of("0123456789") != std::string::npos) return bad;
        count = std::stoi(many);
      }
      if (is.clear(), is >> a) return bad;
      is.clear();
      for (int i : list) if (b == "none") panel[i].faults.clear(); else panel[i].faults[b] = count;
      return is >> a ? bad : "";
    }
    do {
      if (b == "present" || b == "absent") { for (int i : list) panel[i].present = b == "present"; }
      else if (b == "firmware") {
        uint32_t crc;
        if (!(is >> std::hex >> crc >> std::dec)) return bad;
        for (int i : list) panel[i].fw = crc;
      } else if (b == "temp") {
        float t;
        if (!number(is, t) || t < -40 || t > 125) return bad;
        for (int i : list) panel[i].temp = t;
      } else if (b == "windows") {           // the table of the panel's build, in ns
        Table t; int w;
        for (int k = 0; k < 4; ++k) { char c = 0; if (!(is >> w) || w < 0 || w > 65535 || (t[k] = (uint16_t)w, false) || (k < 3 && !(is >> c && c == ','))) return bad; }
        if (!validTable(t)) return bad;
        for (int i : list) panel[i].build = panel[i].now = t;
      } else return bad;
    } while (is >> b);
    return "";
  }
  if (word == "reference") {
    uint32_t crc;
    if (!(is >> std::hex >> crc) || is >> a) return bad;
    reference(crc);
    return "";
  } else if (word == "cable") {              // cable ao ai1 [offset mV, gain] | cable dio1 dio3 | cable ao dio1
    if (!(is >> a >> b)) return bad;
    const int p = port(a), q = port(b), in = analogPort(b);
    if (a == "ao" && in >= 0) {
      Analog x; x.set = x.ao = true;
      std::string rest;
      std::getline(is, rest);
      std::istringstream scale(rest);
      if (scale >> std::ws && !scale.eof() && !(number(scale, x.mv) && number(scale, x.gain) && (scale >> std::ws).eof())) return bad;
      is.clear();
      is.str("");
      analog[in] = x;
    } else if (const int from = a == "ao" ? kAo : p; from >= 0 && q >= 0 && from != q) {
      wire[from][q] = wire[q][from] = true;
    } else return bad;
  } else if (word == "unplug") {
    if (!(is >> a)) return bad;
    if (const int in = analogPort(a); in >= 0) analog[in] = Analog();
    else if (const int p = port(a); p >= 0) { for (int i = 0; i < 5; ++i) wire[p][i] = wire[i][p] = false; }
    else return bad;
  } else if (word == "input") {              // input ai1 2500 | input dio2 high
    if (!(is >> a)) return bad;
    if (const int in = analogPort(a); in >= 0) {
      Analog x; x.set = true;
      if (!number(is, x.mv)) return bad;
      analog[in] = x;
    } else if (const int p = port(a); p >= 0 && is >> b && (b == "high" || b == "low")) fixed_level[p] = b == "high";
    else return bad;
  } else if (word == "supply") {
    float v[3];
    if (!number(is, v[0]) || !number(is, v[1]) || !number(is, v[2]) || v[0] < 0 || v[1] < 0 || v[2] < 0) return bad;
    std::copy(v, v + 3, supply);
  } else if (word == "led") {
    if (!number(is, led_ma) || led_ma < 0) return bad;
  } else if (word == "dio-high") {
    if (!number(is, dio_high_mv)) return bad;
  } else if (word == "noise") {
    if (!number(is, noise_mv)) return bad;
  } else return bad;
  return is >> a ? bad : "";
}

// A line that is refused changes nothing.
std::string set(const std::string &line) {
  static State before;
  before = st;
  const std::string err = apply(line);
  if (!err.empty()) st = before;
  return err;
}

void transfer(uint8_t bus, uint8_t cs, const uint8_t *tx, uint8_t *rx, size_t n) {
  int at = -1;
  for (const auto &s : AC::panel_sets) if (s.cs_pin == cs) at = bus ? s.panel_b1 : s.panel_b0;
  if (rx) std::memset(rx, 0, n);
  if (at < 0 || at >= kPanels || !panel[at].present || simNowUs() < panel[at].deaf_until) return;
  Panel &p = panel[at];
  const bool record = p.reply.size() > 5;    // the answer to a query: this transaction only reads it
  if (rx) std::copy_n(p.reply.begin(), std::min(n, p.reply.size()), rx);
  if (n < 3) return;
  p.reply = {0x81, 0, 0};
  if (!record && tx) message(p, tx, n);
}

bool analogSet(int in) { return analog[in].set; }
float analogMv(int in) {
  const Analog &a = analog[in];
  static uint32_t r = 1;
  r = r * 1664525u + 1013904223u;            // the same sequence in every run
  const float noise = noise_mv * ((r >> 16) / 32768.f - 1);
  return (a.ao ? a.mv + a.gain * simAnalogOutMv() : a.mv) + noise;
}
int digitalLevel(int p) {
  // Everything on the same cables counts, also over a third port; one high output is enough.
  bool on[5] = {}, connected = false, high = false;
  on[p] = true;
  for (int round = 0; round < 4; ++round)
    for (int i = 0; i < 5; ++i) for (int k = 0; k < 5; ++k) on[k] |= on[i] && wire[i][k];
  for (int i = 0; i < 5; ++i) if (i != p && on[i]) {
    connected = true;
    high |= i == kAo ? simAnalogOutMv() >= dio_high_mv : simDriven(i) > 0;
  }
  return connected ? high : fixed_level[p];
}
float supplyMa() {
  float sum = 0, held = 0; bool shows = false;
  for (const Panel &p : panel) if (p.present) {
    sum += light(p);
    if (simNowUs() < p.held_until) held += led_ma;
    shows |= p.cmd && simNowUs() - p.at < kFrameHoldUs;
  }
  return supply[0] + (shows ? supply[1] : 0) + supply[2] * sum + held;
}

std::string json() {
  std::ostringstream o;
  auto tab = [&](const Table &t) { o << '[' << t[0] << ',' << t[1] << ',' << t[2] << ',' << t[3] << ']'; };
  o << "{\"supply_ma\":" << supplyMa() << ",\"ao_mv\":" << simAnalogOutMv() << ",\"panels\":[";
  for (int i = 0; i < kPanels; ++i) {
    const Panel &p = panel[i];
    o << (i ? "," : "") << "{\"panel\":" << i + 1 << ",\"present\":" << (p.present ? "true" : "false") << ",\"mode\":" << (int)p.mode << ",\"windows\":";
    tab(p.now);
    o << ",\"stored\":"; if (p.std_.valid) tab(p.std_.w); else o << "null";
    o << ",\"trig\":"; tab(trigNow(p));
    o << ",\"trig_stored\":"; if (p.trig_stored.valid) tab(p.trig_stored.w); else o << "null";
    o << ",\"command\":" << (int)p.cmd << ",\"range\":" << (int)p.range << ",\"lit\":" << p.lit << ",\"light\":" << light(p)
      << ",\"image\":" << p.crc << ",\"frames\":" << p.frames << ",\"rejected\":" << p.rejected << "}";
  }
  o << "]}";
  return o.str();
}
}  // namespace World
