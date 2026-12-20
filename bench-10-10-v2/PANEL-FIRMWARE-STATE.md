# Panel firmware on the arena_10-10 v2 bench

State on 2026-12-20, end of day (Michael: the v0.5 panels keep the dim image).

| Panels | Image | Size | CRC32 | Note |
|---|---|---|---|---|
| 1 to 10 (v0.5) | `bankon-v05-dim-perframe.bin` | 145976 | 0x8DAF8E22 | Uncommitted test build of panel branch `mreiser/panel-dim-linear`. Normal frames (0x30 family) scan as PR 41; 0x34-family frames run the dim scan. |
| 11 to 20 (v0.4) | `bankon-v04-pr41.bin` | 144304 | 0x23E8FAC1 | Shows its error pattern on a 0x34-family block: send these panels 0x30-family blocks only. |

Controller SD `/firmware/panel.bin`: the dim image (name `v05-dim-perframe`).
Way back for panels 1 to 10: `bankon-v05-pr41.bin` (144304 bytes, CRC32 0x84EB9FA0). All images are in the shared
notes folder, `panel-temp-query-images/` and `panel-dim-test-images/`.
Every v0.5 panel: dim table 53 40 53 33 (build default), scan mode 1, table 7700 9900 16100 11300, nothing stored.
