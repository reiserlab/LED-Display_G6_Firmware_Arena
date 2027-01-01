#include "PanelIdentity.h"

static_assert(PanelIdentity::kRecordBytes + 3 < AC::constants::byte_count_per_response_max,
              "a GET_PANEL_IDENTITY record must fit one response frame");

FLASHMEM void PanelIdentity::clear() {
  memset(page_, 0, sizeof(page_));
  memset(state_, 0, sizeof(state_));
  memset(todo_, 0, sizeof(todo_));
  count_ = 0;
  active_ = false;
  done_ = false;
  ++sweep_id_;
}

bool PanelIdentity::step(IspController &isp) {
  if (!active_) return false;
  while (next_panel_ < count_ && !todo_[next_panel_]) ++next_panel_;
  if (next_panel_ >= count_) {
    active_ = false;
    done_ = true;
    done_ms_ = millis();
    return true;
  }
  const uint8_t i = next_panel_, page = next_page_;
  uint8_t reply[G6::panel_diag_reply_byte_count];
  uint8_t raw[G6::panel_diag_read_byte_count];
  const char *err = "";
  state_[i] |= kAsked;
  bool stop_panel = false;
  if (isp.readPanelRecord(i, G6::cmd_panel_get_bank_windows, reply, raw, &err, page)) {
    if (reply[0] != 0) {
      state_[i] |= kPanelStatus;
    } else if (reply[1] != (uint8_t)(page + 1)) {
      // Older firmware answers every page with page 0: keep it as page 0 and
      // do not ask this panel for the other pages.
      state_[i] |= kWrongFormat;
      if (reply[1] == G6::bank_reply_format) {
        memcpy(page_[i][0], reply + 1, kPageBytes);
        state_[i] |= 1u;
      }
      stop_panel = true;
    } else {
      memcpy(page_[i][page], reply + 1, kPageBytes);
      state_[i] |= (uint8_t)(1u << page);
    }
  } else if (page == 0) {
    stop_panel = true;   // no answer to the first query: firmware without it, or no panel
  }
  if (stop_panel || ++next_page_ >= kPages) {
    next_page_ = 0;
    ++next_panel_;
  }
  return false;
}

uint8_t PanelIdentity::summary(uint8_t *out) const {
  uint8_t full = 0;
  for (uint8_t i = 0; i < count_; ++i) if ((state_[i] & 7u) == 7u) ++full;
  const uint32_t age = done_ ? millis() - done_ms_ : 0;
  out[0] = kVersion;
  out[1] = (uint8_t)((done_ ? 1u : 0u) | (active_ ? 2u : 0u));
  out[2] = count_;
  out[3] = full;
  out[4] = sweep_id_;
  out[5] = active_ && next_panel_ < count_ ? (uint8_t)(next_panel_ + 1) : 0;
  out[6] = (uint8_t)age;
  out[7] = (uint8_t)(age >> 8);
  out[8] = (uint8_t)(age >> 16);
  out[9] = (uint8_t)(age >> 24);
  return kSummaryBytes;
}

uint8_t PanelIdentity::record(uint8_t panel, uint8_t *out) const {
  if (panel < 1 || panel > kPanelsMax) return 0;
  const uint8_t i = (uint8_t)(panel - 1);
  out[0] = state_[i];
  out[1] = sweep_id_;
  memcpy(out + 2, page_[i], kPages * kPageBytes);
  return kRecordBytes;
}

// "[panels] 21: id 7082F8A93607FEEE type 5 serial 305419896 date 9849 cfg 5790 mode 1 std 7700,9900,16100,11300 trig 2567,3300,5367,3767 (derived)"
FLASHMEM void PanelIdentity::print(Print &out) const {
  auto u16 = [](const uint8_t *p) { return (unsigned)(p[0] | (p[1] << 8)); };
  for (uint8_t i = 0; i < count_; ++i) {
    if (!(state_[i] & kAsked)) continue;
    out.printf("[panels] %u:", (unsigned)(i + 1));
    if (state_[i] & 4u) {
      const uint8_t *p = page_[i][2];
      out.print(" id ");
      for (uint8_t k = 0; k < 8; ++k) out.printf("%02X", p[2 + k]);
      if (p[1] & 2u) {
        out.printf(" type %u serial %lu date %u", u16(p + 10),
                   (unsigned long)(p[12] | (p[13] << 8) | ((uint32_t)p[14] << 16) | ((uint32_t)p[15] << 24)),
                   u16(p + 16));
      } else {
        out.print(" no label");
      }
      out.printf(" cfg %04X", u16(p + 18));
    }
    if (state_[i] & 1u) {
      const uint8_t *p = page_[i][0];
      out.printf(" mode %u std %u,%u,%u,%u", (unsigned)p[2], u16(p + 3), u16(p + 5), u16(p + 7), u16(p + 9));
    }
    if (state_[i] & 2u) {
      const uint8_t *p = page_[i][1];
      out.printf(" trig %u,%u,%u,%u%s", u16(p + 3), u16(p + 5), u16(p + 7), u16(p + 9),
                 (p[1] & 8u) ? " (derived)" : (p[1] & 4u) ? " (stored)" : " (session)");
    }
    if (!(state_[i] & 7u)) out.print(" no answer");
    if (state_[i] & kWrongFormat) out.print(" [firmware without pages]");
    if (state_[i] & kPanelStatus) out.print(" [panel status not 0]");
    if (state_[i] & kStale) out.print(" [written to since the sweep]");
    out.println();
  }
}
