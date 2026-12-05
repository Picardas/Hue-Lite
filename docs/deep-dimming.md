# Deep dimming on Philips Hue bulbs

Hue-Lite sends raw `brightness: 2` (`HUE_MIN_BRIGHTNESS = 2` in `const.py`) whenever a Philips or Signify bulb is set to `1%`, instead of Home Assistant's normal `1%` rounding of `3`.

## Why `2` instead of `1`

On a live `Signify Netherlands B.V.` `LCA008` bulb paired via ZHA, raw `brightness: 1` turns the bulb physically dark (off) in both Nightlight red (`xy_color: [0.67, 0.32]`) and warm white (`2000 K`), even though Home Assistant reports `state: "on", brightness: 1`. Raw `brightness: 2` stays visibly lit across Nightlight red, `2000 K` warm white, and cold starts from `off`, while Home Assistant still rounds `round(2 / 255 * 100)` to `1%` so dashboard sliders do not jump back.

The likely cause (to be confirmed via the ZHA cluster check below) is Zigbee ZCL *Move to Level (with On/Off)* switching the bulb off at `min_level` while ZHA leaves the entity state optimistically `on`.

## Repeatable test procedure for newer bulbs

When adding newer Hue bulbs (or testing ZHA / Hue Bridge / Zigbee2MQTT firmware), check the minimum visible level in **Developer Tools → Actions** (`light.turn_on`):

1. **Steady-state levels (`1`, `2`, `3`):** With `transition: 0`, send `brightness: 1`, `brightness: 2`, and `brightness: 3` and note whether light is visible in each of:
   - Nightlight red: `xy_color: [0.67, 0.32]`
   - Warm white: `color_temp_kelvin: 2000`
   - Saturated blue (lowest lumen output on colour LEDs): `xy_color: [0.1532, 0.0475]`
2. **Cold wake from off:** Call `light.turn_off`, wait 2 seconds, then call `light.turn_on` with `transition: 0.4`, `xy_color: [0.67, 0.32]`, and `brightness: 2` (plus `brightness: 1` on newer models). Confirm it lights cleanly without needing a nudge.
3. **ZHA cluster check (ZHA only):** In **Manage Zigbee device**, read `LevelControl` → `min_level`. Then send `brightness: 1` and read `OnOff` → `on_off` to see whether raw `1` switched the bulb off.
4. **Optional dimming-curve eye check:** Compare `raw 2 → 28` (`1% → 11%`) against `raw 128 → 153` (`50% → 60%`). Hue-Lite keeps dimmer and Tap Dial steps linear (`±10%` / `±5–30%`) like Hue's own dimmer steps. If linear steps feel too coarse at the bottom on newer bulbs, the candidate perceptual dimmer-step curve is gamma 2 (`p = 10 * sqrt(pct)`, `p' = p ± step`, `new = round(p'^2 / 100)`, moving at least `1%` and clamping to `[floor, 100]`), which steps a Hue dimmer `1 → 4 → 9 → 16 → 25 → 36 → 49 → 64 → 81 → 100` without affecting sliders (no jump-back) or calibrated scene presets.

## Recorded bulb results

| Model | Integration | Firmware | Date | Raw `1` | Raw `2` | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| Signify Netherlands B.V. `LCA008` | ZHA | — | 2026-12-08 | Dark (HA reports `on`, `1`) | Lit (red, `2000 K`, cold start from `off`) | Blue (`xy [0.1532, 0.0475]`), firmware version and ZHA `min_level`/`on_off` cluster check still to run. |
| Signify Netherlands B.V. `LCT015` | ZHA | — | — | Untested | Untested | Ready to test. |
