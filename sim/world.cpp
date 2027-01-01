// The panels, cables and supply of the simulated arena. See world.h; world.txt shows the
// settings. TRIAL (LAB-399).
//
// The panel model answers as the panel firmware does on the SPI bus. sim/panel/ holds the files of that firmware
// that need nothing of the processor (exact copies): the lengths of the messages, the panel types, the window tables and the
// identity with their checks and answers, how a panel chooses its table, the temperature record, and what the tail of a confirmation carries.
// The order of the checks, the errors and the confirmations are written here after the rest of it; sim/linkage.py
// names those files, and GitHub's checks say when one of them changed. Not modeled: the panel's own timing, the scan of
// the LEDs, a firmware update, and pattern frames stored in the panel.
#include "world.h"
#include "ArenaConfig.h"
#include "Crc.h"
#include "G6PanelProtocol.h"
#include "constants.h"
#include "kept.h"
#undef volatile   // as in arena_sim.cpp
#undef __asm__
#undef asm
#include <array>
#include <cmath>
#include <cstring>
#include <map>
#include <sstream>
#include <unordered_map>
#include <vector>

namespace PanelFw {
#include "panel/bank_store_logic.h"
#include "panel/diag_logic.h"
#include "panel/isp_logic.h"
#include "panel/panel_types.h"
#include "panel/protocol.cpp"
#include "panel/reply_tail_logic.h"
#include "panel/scan_config.h"
#include "panel/single_led_logic.h"
}  // namespace PanelFw

namespace World {
namespace {
using namespace PanelFw;
constexpr int kPanels = AC::constants::panel_count_per_frame;
constexpr uint32_t kFlashUs = 200000;        // a panel is deaf this long while it stores a table
constexpr uint32_t kGlyphUs = 3000000;       // constants.cpp of the panel: an error glyph shows this long
constexpr uint32_t kGlyphPauseUs = 5000000;  // and no second one sooner
constexpr uint32_t kNoTypePauseUs = 100000;  // but PE06 for a panel without a type comes again with the next lit frame
constexpr uint32_t kSampleUs = 100000;       // diag.cpp: a new temperature at most this often
constexpr uint32_t kFrameHoldUs = 20000;     // a one-shot frame that is not repeated goes dark

struct PanelState {                          // plain data: a restart of the controller keeps all of it
  bool present = false, clocked = false;     // clocked: since its chip select went down
  uint32_t fw = 0x0B0B0005;
  float temp = 31;
  BankStore::State bank;
  BankStore::TrigState trig;
  BankStore::Info info = {PanelType::kFourColorV05, 0, 0}; bool info_valid = true;   // the label; its type gives the table
  uint8_t confirmation[3] = {0x81, 0, 0};    // what the next transaction clocks out first
  uint16_t tail_word = 0;                    // and then
  Tail::Scheduler tail; bool tail_allowed = false;
  uint64_t started_at = 0, deaf_until = 0, sampled_at = 0;
  uint32_t nonce = 0;
  // the last frame
  uint8_t cmd = 0, range = 0; float lit = 0; uint32_t crc = 0, frames = 0, rejected = 0; uint64_t at = 0;
  uint64_t glyph_until = 0, raised_at = 0; uint8_t glyph = 0;   // the error glyph, the last error
  uint32_t messages = 0, errors = 0, samples = 0;
  uint64_t held_until = 0;                   // one LED is held on (LED scan)
  PanelState();
};
// The row of its type. Null: no label, or a type that the firmware does not know. Such a panel shows no frame (PE06).
const PanelType::Row *typeOf(const PanelState &p) { return p.info_valid ? PanelType::find(p.info.type) : PanelType::default_row(); }
BankStore::Config tableOf(const ScanConfig &s) {
  BankStore::Config c;
  c.mode = (uint8_t)s.mode;
  std::copy_n(s.window_ns, 4, c.window_ns);
  return c;
}
void bootTables(PanelState &p) {             // the tables of the type, then what is stored
  p.bank.build_default = tableOf(scan_config_of(typeOf(p)));
  const ScanConfig s = scan_config_boot(typeOf(p), p.bank.stored_valid ? &p.bank.stored : nullptr,
                                        p.trig.stored_valid ? p.trig.stored : nullptr, p.trig.stored_flags);
  p.bank.active = tableOf(s);
  p.trig.set = s.trig_set; p.trig.flags = s.trig_rising ? BankStore::kTrigRising : 0;
  std::copy_n(s.trig_ns, 4, p.trig.active);
}
void setLabel(PanelState &p, bool valid, const BankStore::Info &info) {
  const PanelType::Row *was = typeOf(p);
  p.info_valid = valid; p.info = valid ? info : BankStore::Info{};
  if (typeOf(p) == was) return;              // the tables in use stay, also those that are not stored
  bootTables(p);
  if (scan_type_changed(scan_config_of(was), scan_config_of(typeOf(p)))) p.cmd = 0, p.held_until = 0;   // what it shows was for the old type
  else if (p.glyph == 6) p.glyph_until = 0;
}
PanelState::PanelState() { bank.applied = trig.applied = true; bootTables(*this); }
struct Panel : PanelState {
  std::vector<uint8_t> reply;                // the answer to a query: the next transaction only reads it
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
struct Wiring {
Analog analog[2];
bool wire[5][5] = {};                        // a cable between two ports
float dio_high_mv = 2000;                    // a digital input reads high from here on
int fixed_level[4] = {0, 0, 0, 0};
float supply[3] = {0, 0, 0};                 // mA: controller, panels that show frames, each panel with all LEDs at range 0
float led_ma = 0;                            // one LED held on; 0: panels without that command
float noise_mv = 0;
};
struct State : Wiring { Panel panel[kPanels]; } st;   // everything a setting can change, except the card
auto &panel = st.panel; auto &analog = st.analog; auto &wire = st.wire; auto &fixed_level = st.fixed_level;
auto &supply = st.supply; auto &led_ma = st.led_ma; auto &noise_mv = st.noise_mv; auto &dio_high_mv = st.dio_high_mv;

uint8_t checkOf(const uint8_t *m, size_t n) { // without the parity bit
  std::vector<uint8_t> v(m, m + n);
  v[0] &= 0x7F;
  return G6::crc8_autosar(v.data(), n);
}
void confirm(Panel &p, uint8_t version, uint8_t cmd, uint8_t check) {
  const int ones = __builtin_popcount(version) + __builtin_popcount(cmd) + __builtin_popcount(check);
  p.confirmation[0] = (uint8_t)(version | (ones & 1) << 7); p.confirmation[1] = cmd; p.confirmation[2] = check;
}
void raise(Panel &p, uint8_t slot, bool no_type = false) {   // 1 to 6: PE01 to PE06
  const uint64_t now = simNowUs();
  const bool shows = !p.raised_at || now - p.raised_at >= (no_type ? kNoTypePauseUs : kGlyphPauseUs);
  if (shows || !no_type) p.raised_at = now;
  if (!shows) return;
  p.glyph_until = now + kGlyphUs; p.glyph = slot; ++p.errors;
  p.tail.note_error(slot);
}
// Status, payload, check.
void answer(Panel &p, std::vector<uint8_t> v) { v.push_back(G6::crc8_autosar(v.data(), v.size())); p.reply = v; }

void trigNow(Panel &p) {
  if (!p.trig.set) { BankStore::derive_trig(p.bank.active.window_ns, BankStore::kTrigDerivedScale, p.trig.active); p.trig.flags = 0; }
}
bool page(Panel &p, uint8_t n) {             // bank_store.cpp, arm_reply()
  if (n > BankStore::kPageInfo) return false;
  const uint8_t i = (uint8_t)(&p - panel), chip[8] = {0xE6, 0x61, 0x38, 0x52, 0x83, 0x00, (uint8_t)((i + 1) * 37), (uint8_t)(i + 1)};
  trigNow(p);
  p.reply.resize(BankStore::kReplyLen);
  if (n == BankStore::kPageStd) BankStore::pack_reply(p.bank, 0, p.reply.data());
  else if (n == BankStore::kPageTrig) BankStore::pack_trig_reply(p.trig, 0, p.reply.data());
  else BankStore::pack_info_reply(chip, true, p.info_valid, p.info, typeOf(p), false,
                                  BankStore::config_crc(p.bank.active.mode, p.bank.active.window_ns, p.trig.set, p.trig.active, p.trig.flags,
                                                        PanelType::scan_row(typeOf(p)).dead_ns), 0, p.reply.data());
  return true;
}
// 0x05, 0x07, 0x08: sets, stores or erases. False: refused, and nothing changed.
bool setRecord(Panel &p, uint8_t cmd, const uint8_t *payload) {
  uint8_t action, flags = 0;
  uint16_t w[Bank::kNumBanks] = {};
  BankStore::Config c = p.bank.build_default;
  BankStore::Info info;
  if (cmd == CMD_ID_SET_BANK_WINDOWS ? !BankStore::parse_set(payload, action, c)
      : cmd == CMD_ID_SET_TRIG_WINDOWS ? !BankStore::parse_set_trig(payload, action, w, flags)
                                       : !BankStore::parse_set_info(payload, action, info)) return false;
  if (!typeOf(p) && cmd != CMD_ID_SET_PANEL_INFO && action != BankStore::kActionErase) return false;
  if (p.fault("keeps-table")) return true;
  const bool store = action == BankStore::kActionStore, keep = action == BankStore::kActionApply;
  bool writes;                               // storing what is stored writes nothing
  if (cmd == CMD_ID_SET_BANK_WINDOWS) {
    writes = store ? !p.bank.stored_valid || !BankStore::same(c, p.bank.stored) : p.bank.stored_valid;
    p.bank.active = c;
    if (!keep) { p.bank.stored_valid = store; p.bank.stored = c; }
  } else if (cmd == CMD_ID_SET_TRIG_WINDOWS) {
    writes = store ? !p.trig.stored_valid || flags != p.trig.stored_flags || !BankStore::same_windows(w, p.trig.stored) : p.trig.stored_valid;
    p.trig.set = store || keep; p.trig.flags = flags;
    std::copy_n(w, 4, p.trig.active);
    if (!keep) { p.trig.stored_valid = store; p.trig.stored_flags = flags; std::copy_n(w, 4, p.trig.stored); }
  } else {
    writes = store ? !p.info_valid || !BankStore::same(info, p.info) : p.info_valid;
    setLabel(p, store, info);
  }
  if (writes && !keep) p.deaf_until = simNowUs() + kFlashUs;
  return true;
}

void frame(Panel &p, const uint8_t *m, size_t n) {
  const bool gray = n == G6::block_byte_count_gs16;
  uint32_t sum = 0;
  for (size_t i = 2; i < n - 1; ++i) sum += gray ? (m[i] >> 4) + (m[i] & 15) : __builtin_popcount(m[i]);
  if (!typeOf(p) && sum && Scan::range_valid(m[n - 1])) { raise(p, 6, true); return; }   // dark frames pass
  p.lit = sum / (gray ? 6000.f : 400.f);
  p.cmd = m[1]; p.range = m[n - 1]; p.at = simNowUs(); ++p.frames;
  p.crc = G6::crc32_update(0xFFFFFFFFu, m + 2, n - 3) ^ 0xFFFFFFFFu;
}

void isp(Panel &p, const uint8_t *m) {       // isp.cpp, as far as the check of the running firmware needs it
  const auto u32 = [](const uint8_t *b) { return BankStore::get32(b); };
  std::vector<uint8_t> v = {1};              // no session: a firmware update is not modeled
  const auto add = [&](uint32_t x, int bytes) { for (int i = 0; i < bytes; ++i) v.push_back((uint8_t)(x >> 8 * i)); };
  if (m[1] == CMD_ID_ISP_ENTER && std::memcmp(m + 2, "G6PANELISPENTER\0ISP!", 20) == 0) {
    p.nonce = 0x5A000000u + (uint32_t)(&p - panel);
    v[0] = 0; add(p.nonce, 4); add(Isp::kStageMax, 4); add(Isp::kPageBytes, 2); add(Isp::kSectorBytes, 2); add(0, 4); add(0, 1);
  } else if (m[1] == CMD_ID_ISP_VERIFY_CRC) {
    v[0] = u32(m + 8) != p.nonce ? 2 : u32(m + 12) == p.fw ? 0 : 5;
    if (v[0] != 2) add(p.fw, 4);
  } else if (m[1] == CMD_ID_ISP_EXIT_REBOOT) return;
  else ++p.rejected;                         // also an entry without its key
  answer(p, v);
}

// messenger.cpp, update(): the checks in their order, the command, the errors, the confirmation.
void message(Panel &p, const uint8_t *m, size_t n) {
  const uint8_t version = m[0] & 0x7F, cmd = n > 1 ? m[1] : 0;
  const bool glyph = simNowUs() < p.glyph_until;
  const bool no_hold = cmd == CMD_ID_HOLD_SINGLE_LED && led_ma <= 0;   // panel firmware from before this command
  const auto size = PAYLOAD_SIZE_UMAP.find(cmd);
  const bool known = size != PAYLOAD_SIZE_UMAP.end() && !no_hold;
  const uint8_t code = !(n > 1 ? G6::validate_parity(m, n) : __builtin_parity(m[0]) == 0) ? 2 : n < MESSAGE_MINIMUM_SIZE || (known && n != size->second + HEADER_SIZE) ? 3
                       : version != (no_hold ? CMD_PROTOCOL_V1 : command_protocol_version(cmd)) ? 4 : !known ? 1 : 0;
  ++p.messages;
  p.held_until = 0;                          // any message ends a hold
  p.tail_allowed = (!code || code == 1) && Isp::retires_boot_indicator(cmd);
  if (code) { ++p.rejected; if (!glyph) raise(p, code); return; }
  const bool label = cmd == CMD_ID_SET_PANEL_INFO;   // also taken while a glyph shows: it ends PE06
  if (glyph && !label && cmd != CMD_ID_QUERY_DIAGNOSTIC && cmd != CMD_ID_GET_BANK_WINDOWS) return;

  const uint8_t *payload = m + HEADER_SIZE;
  bool same = true;                          // the bytes of a communication check
  switch (cmd) {
    case CMD_ID_COMMS_CHECK: for (size_t i = 0; i < PAYLOAD_COMMS_CHECK; ++i) same &= payload[i] == i; break;
    case CMD_ID_QUERY_DIAGNOSTIC: {
      ++p.samples; p.sampled_at = simNowUs();
      Diag::Snapshot s;
      s.temp_avg = s.temp_last = (int16_t)std::lround(p.temp * 10);
      s.samples = Diag::sat16(p.samples); s.msg_count = p.messages; s.errors_shown = Diag::sat16(p.errors);
      p.reply.resize(Diag::kReplyLen);
      Diag::pack_reply(s, 0, p.reply.data());
      break;
    }
    case CMD_ID_GET_BANK_WINDOWS:
      if (p.fault("no-table")) p.reply.assign(BankStore::kReplyLen, 0);
      else if (!page(p, payload[0])) raise(p, 5);
      break;
    case CMD_ID_SET_BANK_WINDOWS: case CMD_ID_SET_TRIG_WINDOWS: case CMD_ID_SET_PANEL_INFO:
      if (!setRecord(p, cmd, payload)) raise(p, 5);
      break;
    case CMD_ID_HOLD_SINGLE_LED:
      if (!SingleLed::position_ok(payload[0], payload[1])) { raise(p, 5); break; }
      p.cmd = 0; p.held_until = simNowUs() + SingleLed::hold_ms(payload[2]) * 1000ull;
      break;
    case CMD_ID_ERROR_DISPLAY: raise(p, payload[1] || payload[2] ? 5 : payload[0]); break;
    default:
      if (cmd >= CMD_ID_ISP_ENTER) isp(p, m);
      else if (DISPLAY_COMMANDS_UMAP.count(cmd)) frame(p, m, n);
      else { ++p.rejected; p.cmd = 0; }      // a stored pattern frame: not modeled, so the panel is dark
  }
  if (!p.reply.empty() || (glyph && !label)) return;
  if (same) confirm(p, version, cmd, checkOf(m, n)); else confirm(p, version, 0xFF, 0);
}

// Between two messages: a new temperature, and what the next confirmation says after its three bytes.
void prepare(Panel &p) {
  const uint64_t now = simNowUs();
  if (now - p.sampled_at >= kSampleUs || !p.samples) { ++p.samples; p.sampled_at = now; p.tail.note_temperature((int16_t)std::lround(p.temp * 10)); }
  Tail::Inputs in;
  in.now_ms = (uint32_t)((now - p.started_at) / 1000); in.error_showing = now < p.glyph_until; in.errors_shown = p.errors;
  p.tail_word = p.tail_allowed ? p.tail.next(in) : 0;
}

// The light of one panel now, 0 to 1 (1 = every LED at full level, range 0). A triggered
// pattern is dark: no trigger is modeled.
float light(const Panel &p) {
  const uint8_t mode = p.cmd & 3;
  if (!p.present || !p.cmd || p.range > G6::range_max || mode == 2 || simNowUs() < p.glyph_until) return 0;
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
    BankStore::Config t = {}; bool table = false;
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
      } else if (b == "type") {              // the type in its label; 0: no label
        int t;
        if (!(is >> t) || t < 0 || t > 65535) return bad;
        for (int i : list) setLabel(panel[i], t, {(uint16_t)t, panel[i].info.serial, panel[i].info.date});
      } else if (b == "windows") {           // a table stored in the panel, in ns, in place of the one of its type
        int w;
        for (int k = 0; k < 4; ++k) { char c = 0; if (!(is >> w) || w < 0 || w > 65535 || (t.window_ns[k] = (uint16_t)w, false) || (k < 3 && !(is >> c && c == ','))) return bad; }
        if (!BankStore::valid(t)) return bad;
        table = true;
      } else return bad;
    } while (is >> b);
    if (table) for (int i : list) {          // with the scan mode of the type, also of one that comes later in the line
      BankStore::State &bank = panel[i].bank;
      t.mode = bank.build_default.mode;
      bank.stored = t; bank.stored_valid = true;
      if (typeOf(panel[i])) bank.active = t;
    }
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
  if (n == 0) return;
  Panel &p = panel[at];
  p.clocked = true;
  if (!p.reply.empty()) {                    // this transaction only reads the answer to a query
    if (rx) std::copy_n(p.reply.begin(), std::min(n, p.reply.size()), rx);
    p.reply.clear();
  } else {
    const uint8_t out[5] = {p.confirmation[0], p.confirmation[1], p.confirmation[2], (uint8_t)(p.tail_word >> 8), (uint8_t)p.tail_word};
    if (rx) std::copy_n(out, std::min(n, sizeof out), rx);
    if (p.tail_allowed && n >= 5) p.tail.sent((uint32_t)((simNowUs() - p.started_at) / 1000));
    if (n >= 3) confirm(p, 1, 0, 0);
    if (tx) message(p, tx, n);
  }
  prepare(p);
}

// Two panels share a chip select. One that gets no clock in that time drops the answer that it held ready (diag_logic.h).
void released(uint8_t cs) {
  for (const auto &s : AC::panel_sets) if (s.cs_pin == cs) for (int at : {(int)s.panel_b0, (int)s.panel_b1}) if (at >= 0 && at < kPanels) {
    if (!panel[at].clocked) panel[at].reply.clear();
    panel[at].clocked = false;
  }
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

// A panel after its power was off: dark, with the tables that it has stored, else those of its type.
static void startPanel(Panel &p) {
  PanelState s;
  s.present = p.present; s.fw = p.fw; s.temp = p.temp; s.started_at = simNowUs();
  s.bank.stored_valid = p.bank.stored_valid; s.bank.stored = p.bank.stored;
  s.trig.stored_valid = p.trig.stored_valid; s.trig.stored_flags = p.trig.stored_flags;
  std::copy_n(p.trig.stored, 4, s.trig.stored);
  s.info = p.info; s.info_valid = p.info_valid;
  bootTables(s);
  static_cast<PanelState &>(p) = s;
  p.reply.clear();
}
void kept(Kept &k, bool power) {
  k.plain(static_cast<Wiring &>(st));
  for (Panel &p : panel) {
    k.plain(static_cast<PanelState &>(p)); k.list(p.reply);
    k.names(p.faults, [&](int &times) { k.plain(times); });
    if (power && k.reading) startPanel(p);
  }
}

std::string json() {
  std::ostringstream o;
  auto tab = [&](const uint16_t *t) { o << '[' << t[0] << ',' << t[1] << ',' << t[2] << ',' << t[3] << ']'; };
  o << "{\"supply_ma\":" << supplyMa() << ",\"ao_mv\":" << simAnalogOutMv() << ",\"panels\":[";
  for (int i = 0; i < kPanels; ++i) {
    Panel &p = panel[i];
    trigNow(p);
    o << (i ? "," : "") << "{\"panel\":" << i + 1 << ",\"present\":" << (p.present ? "true" : "false") << ",\"type\":" << (p.info_valid ? p.info.type : 0) << ",\"mode\":" << (int)p.bank.active.mode << ",\"windows\":";
    tab(p.bank.active.window_ns);
    o << ",\"stored\":"; if (p.bank.stored_valid) tab(p.bank.stored.window_ns); else o << "null";
    o << ",\"trig\":"; tab(p.trig.active);
    o << ",\"trig_stored\":"; if (p.trig.stored_valid) tab(p.trig.stored); else o << "null";
    o << ",\"error\":" << (simNowUs() < p.glyph_until ? (int)p.glyph : 0);
    o << ",\"command\":" << (int)p.cmd << ",\"range\":" << (int)p.range << ",\"lit\":" << p.lit << ",\"light\":" << light(p)
      << ",\"image\":" << p.crc << ",\"frames\":" << p.frames << ",\"rejected\":" << p.rejected << "}";
  }
  o << "]}";
  return o.str();
}
}  // namespace World
