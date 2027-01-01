# Dim scan logs of 2026-12-20: which to use

| Log | Image on the panels | Use |
|---|---|---|
| `dim-scan_20261220_run1` | panel 3: first "mode image" (CRC 0x55361BD6) | Good. The "vs lvl15 d255" column of the C1 / C2 level 15 rows is each row against itself (1.000): take the gap effect from the VIS values against B2 / B3. Series H is a color split, not a loading test. |
| `dim-scan-dryrun_pr41`, `dim-scan-pilot` | PR 41 image / mode image | Script checks only. |
| `dim-perframe_20261220_run1` | panel 3: per-frame image (CRC 0x8DAF8E22) | **Do not use the dim values.** The dim frame went to all panels; the 19 PR 41 panels showed their error pattern (constant floor of N/18.6). |
| `dim-perframe_20261220_run2` | same | Good: only panel 3 got the dim family. |
| `dim-arena_20261220_run1` | panels 1 to 10: per-frame image | Good, except **R2 level 1 (0.001048, 3.4 x expected): outlier, cause unknown.** Repeats in `dim-arena_20261220_R2_repeat_console.txt`: N/2793, N/2801, N/2801. |
| `dim-transition_20261220_run1` | same | Direct switches between normal and dim frames; frame-share test. |
| `dim-v04_20261220_V0_console.txt` | panels 11 to 20: PR 41 v0.4 | Light of the v0.4 panels on the sensor at panel 3 (normal frame, level 1): 0.0201 against 0.1144 from panels 1 to 10. |
| `dim-arena_20261220_run2`, `dim-perframe_20261220_run3` | panels 1 to 10: per-frame image | Reruns after the Codex fixes to the scripts. |

P3 / P4 / P6 of the per-frame runs start from all-off like every point: they show that no table command is needed
between dim and normal frames, not a direct frame-to-frame switch (that is `dim-transition`).
