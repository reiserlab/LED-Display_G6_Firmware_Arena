#include "protocol.h"

// Protocol versions. V1 = live SPI display (header 0x01 / 0x81). V2 = PSRAM-
// backed display (header 0x02 / 0x82, LAB-41/42). Inbound version is gated
// per-command (see command_protocol_version); outgoing CIPO echoes the inbound
// version, so CMD_PROTOCOL stays V1 as the default for V1 helpers.
const uint8_t CMD_PROTOCOL_V1 = 0x01;
const uint8_t CMD_PROTOCOL_V2 = 0x02;
const uint8_t CMD_PROTOCOL_V3 = 0x03;
const uint8_t CMD_PROTOCOL = CMD_PROTOCOL_V1;  // default outgoing version

// Header and payload sizes
const size_t HEADER_SIZE = 2;
const size_t PAYLOAD_MINIMUM_SIZE = 1;
const size_t PAYLOAD_COMMS_CHECK = 200;
const size_t PAYLOAD_DISPLAY_GRAY_2 = 51;    // 50 pattern + 1 range
const size_t PAYLOAD_DISPLAY_GRAY_16 = 201;  // 200 pattern + 1 range
const size_t PAYLOAD_ERROR_DISPLAY = 3;      // 24-bit LE slot index (V3 0x70-compatible)
const size_t PAYLOAD_DISPLAY_PSRAM = 2;      // 16-bit LE PSRAM frame index
const size_t PAYLOAD_DISPLAY_PSRAM_RANGE = 3; // 16-bit LE index + 1 B range
const size_t PAYLOAD_QUERY_DIAGNOSTIC = 3;   // reserved; pads the message to 5 bytes
const size_t PAYLOAD_HOLD_SINGLE_LED = 3;    // row, col, hold (10 ms units)
const size_t PAYLOAD_SET_BANK_WINDOWS = 11;  // action, mode, 4 x uint16 LE ns, crc8
const size_t PAYLOAD_GET_BANK_WINDOWS = 3;   // page, 2 reserved
const size_t PAYLOAD_SET_TRIG_WINDOWS = 11;  // action, flags (trigger edge), 4 x uint16 LE ns, crc8
const size_t PAYLOAD_SET_PANEL_INFO = 11;    // action, 0, type, serial, date, crc8
const size_t MESSAGE_MINIMUM_SIZE = HEADER_SIZE + PAYLOAD_MINIMUM_SIZE;

const PayloadSizeUMap PAYLOAD_SIZE_UMAP {
    {CMD_ID_COMMS_CHECK,                 PAYLOAD_COMMS_CHECK},
    // V1 display commands all share payload shape per gray level (Oneshot,
    // Persistent, Triggered, Gated only differ in low nibble = mode).
    {CMD_ID_DISPLAY_GRAY_2,              PAYLOAD_DISPLAY_GRAY_2},
    {CMD_ID_DISPLAY_GRAY_2_PERSIST,      PAYLOAD_DISPLAY_GRAY_2},
    {CMD_ID_DISPLAY_GRAY_2_TRIGGERED,    PAYLOAD_DISPLAY_GRAY_2},
    {CMD_ID_DISPLAY_GRAY_2_GATED,        PAYLOAD_DISPLAY_GRAY_2},
    {CMD_ID_DISPLAY_GRAY_16,             PAYLOAD_DISPLAY_GRAY_16},
    {CMD_ID_DISPLAY_GRAY_16_PERSIST,     PAYLOAD_DISPLAY_GRAY_16},
    {CMD_ID_DISPLAY_GRAY_16_TRIGGERED,   PAYLOAD_DISPLAY_GRAY_16},
    {CMD_ID_DISPLAY_GRAY_16_GATED,       PAYLOAD_DISPLAY_GRAY_16},
    {CMD_ID_ERROR_DISPLAY,               PAYLOAD_ERROR_DISPLAY},
    // V2 PSRAM display commands. 0x5x: 2 B LE index (range stored with the frame). 0x6x: 2 B
    // LE index + 1 B range. All four modes share a payload shape.
    {CMD_ID_DISPLAY_PSRAM,               PAYLOAD_DISPLAY_PSRAM},
    {CMD_ID_DISPLAY_PSRAM_PERSIST,       PAYLOAD_DISPLAY_PSRAM},
    {CMD_ID_DISPLAY_PSRAM_TRIGGERED,     PAYLOAD_DISPLAY_PSRAM},
    {CMD_ID_DISPLAY_PSRAM_GATED,         PAYLOAD_DISPLAY_PSRAM},
    {CMD_ID_DISPLAY_PSRAM_RANGE,           PAYLOAD_DISPLAY_PSRAM_RANGE},
    {CMD_ID_DISPLAY_PSRAM_RANGE_PERSIST,   PAYLOAD_DISPLAY_PSRAM_RANGE},
    {CMD_ID_DISPLAY_PSRAM_RANGE_TRIGGERED, PAYLOAD_DISPLAY_PSRAM_RANGE},
    {CMD_ID_DISPLAY_PSRAM_RANGE_GATED,     PAYLOAD_DISPLAY_PSRAM_RANGE},
    // V3 diagnostics query: 3 reserved bytes (5-byte message; see diag_logic.h).
    {CMD_ID_QUERY_DIAGNOSTIC,            PAYLOAD_QUERY_DIAGNOSTIC},
    // V3 debug single-LED hold and scan-configuration set / get.
    {CMD_ID_HOLD_SINGLE_LED,             PAYLOAD_HOLD_SINGLE_LED},
    {CMD_ID_SET_BANK_WINDOWS,            PAYLOAD_SET_BANK_WINDOWS},
    {CMD_ID_GET_BANK_WINDOWS,            PAYLOAD_GET_BANK_WINDOWS},
    {CMD_ID_SET_TRIG_WINDOWS,            PAYLOAD_SET_TRIG_WINDOWS},
    {CMD_ID_SET_PANEL_INFO,              PAYLOAD_SET_PANEL_INFO},
    // ISP payloads (bytes after the 2-byte header). Must match IspController.
    {CMD_ID_ISP_ENTER,                   20},   // sentinel(16) + token(4)
    {CMD_ID_ISP_WRITE_PAGE,              267},  // page_idx(3)+nonce(4)+data(256)+crc32(4)
    {CMD_ID_ISP_VERIFY_STAGED,           11},   // nonce(4)+len(3)+crc32(4)
    {CMD_ID_ISP_COMMIT,                  7},    // nonce(4)+len(3)
    {CMD_ID_ISP_VERIFY_CRC,              14},   // start(3)+len(3)+nonce(4)+crc32(4)
    {CMD_ID_ISP_EXIT_REBOOT,             5},    // nonce(4)+mode(1)
};

// Per-command protocol version. Disjoint opcode ranges mean a simple switch
// is enough; unknown opcodes default to V1 (see header note).
uint8_t command_protocol_version(uint8_t cmd) {
    switch (cmd) {
        case CMD_ID_RESET_PSRAM:
        case CMD_ID_SET_PSRAM_GRAY_16:
        case CMD_ID_DISPLAY_PSRAM:
        case CMD_ID_DISPLAY_PSRAM_PERSIST:
        case CMD_ID_DISPLAY_PSRAM_TRIGGERED:
        case CMD_ID_DISPLAY_PSRAM_GATED:
        case CMD_ID_DISPLAY_PSRAM_RANGE:
        case CMD_ID_DISPLAY_PSRAM_RANGE_PERSIST:
        case CMD_ID_DISPLAY_PSRAM_RANGE_TRIGGERED:
        case CMD_ID_DISPLAY_PSRAM_RANGE_GATED:
            return CMD_PROTOCOL_V2;
        case CMD_ID_QUERY_DIAGNOSTIC:
        case CMD_ID_RESET_DIAGNOSTICS:
        case CMD_ID_HOLD_SINGLE_LED:
        case CMD_ID_SET_BANK_WINDOWS:
        case CMD_ID_GET_BANK_WINDOWS:
        case CMD_ID_SET_TRIG_WINDOWS:
        case CMD_ID_SET_PANEL_INFO:
            return CMD_PROTOCOL_V3;
        default:
            return CMD_PROTOCOL_V1;
    }
}

const DisplayCommandsUMap DISPLAY_COMMANDS_UMAP {
    {CMD_ID_DISPLAY_GRAY_2,              0},
    {CMD_ID_DISPLAY_GRAY_2_PERSIST,      0},
    {CMD_ID_DISPLAY_GRAY_2_TRIGGERED,    0},
    {CMD_ID_DISPLAY_GRAY_2_GATED,        0},
    {CMD_ID_DISPLAY_GRAY_16,             0},
    {CMD_ID_DISPLAY_GRAY_16_PERSIST,     0},
    {CMD_ID_DISPLAY_GRAY_16_TRIGGERED,   0},
    {CMD_ID_DISPLAY_GRAY_16_GATED,       0},
};
const GrayLevelUMap GRAY_LEVEL_UMAP  {
    {GrayLevel::Gray_2,   2},
    {GrayLevel::Gray_16, 16},
};
