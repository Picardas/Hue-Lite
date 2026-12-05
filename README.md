# Hue-Lite

[![Validate](https://github.com/Picardas/Hue-Lite/actions/workflows/validate.yml/badge.svg)](https://github.com/Picardas/Hue-Lite/actions/workflows/validate.yml)
[![HACS: custom](https://img.shields.io/badge/HACS-custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![Home Assistant 2026.10+](https://img.shields.io/badge/Home%20Assistant-2026.10%2B-18BCF2.svg)](https://www.home-assistant.io/)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-green.svg)](LICENSE)

**Philips Hue's lighting behaviour for any lights in Home Assistant, without a
Hue Bridge.** Hue-Lite gives you:
- Hue's scenes, plus a **Natural light** scene that follows the sun.
- Colour scenes that drift slowly, and **scenes of your own**.
- An **evening routine**, **wake up**, **coming and leaving home**, and
  **Away**.
- **Hue dimmer switches, Tap Dials and wall switches**.
- A **Lights dashboard** that builds itself.

Lights join in by **area** and **label**, with no YAML for each light.

| ![Editing a room's scenes: drag to reorder, the eye hides one, the pencil changes one, + makes one](docs/images/edit-scenes.png) | ![The routines: wake up, the evening routine, coming and going, and Away](docs/images/routines.png) | ![A switch's lights and the scenes it steps through](docs/images/dimmers.png) |
| :---: | :---: | :---: |
| Each room's scenes: reorder, hide, change or add your own | Wake up, evening, coming & going, Away | Each dimmer, dial or wall switch's lights and scenes |

<sub>The screenshots show the Lights dashboard with sample lights.</sub>

> [!NOTE]
> **Hue-Lite is vibe-coded.** It was built by prompting an AI coding
> assistant (Claude Code), not written by hand. It runs a real home every
> day and has a test suite that runs on every change. Still, it's a hobby
> project: expect rough edges.

## Features

- **Hue's scenes on any bulb.** Energize, Cool bright, Read, Relax, Rest and
  Nightlight, with Hue's own colours on colour bulbs and a matching colour
  temperature on white ones.
- **Natural light.** One scene that follows the sun: bright and cool in the
  morning, warm in the evening, Rest at night.
- **Colour scenes.** Golden hour, Nebula, Aurora, Ember, Forest and Moonlight.
  Each spreads its colours across a room's bulbs and drifts between them at
  its own pace.
- **Your own scenes.** One colour, or up to eight that drift at their own
  speed, each at its own brightness. Start from scratch or from any built-in
  scene.
- **Routines:**
  - The evening routine comes on before sunset and winds down to bedtime.
  - Wake up brings your lights up like a sunrise.
  - Lights come on when you get home and can go off when everyone leaves.
  - Away switches lights on and off in the evening while nobody's home.
- **Dimming that keeps the scene.** Dim a light and it stays in Natural
  light, or its colour scene keeps drifting, at that level.
- **Auto.** One button puts a light under the routines, with or without
  their labels.
- **Hue dimmer switches** (RWL02x on ZHA), **Hue Tap Dial switches** (RDM002 on
  ZHA) and **SONOFF ZBMINIR2** wall switches (in detached relay mode on ZHA).
  Choose each switch's lights and the scenes it steps through.
- **A dashboard that builds itself** from your areas and labels. It's shared
  by every phone and browser, and a card puts any light or room on your other
  dashboards.

## Installation

Hue-Lite needs Home Assistant 2026.10 or later.

**With [HACS](https://hacs.xyz)** (recommended):
1. In HACS, open ⋮ → **Custom repositories**.
2. Add `https://github.com/Picardas/Hue-Lite` as an **Integration**.
3. Download **Hue-Lite**, then restart Home Assistant.

**By hand:** copy `custom_components/hue_lite` into your configuration's
`custom_components/` folder, then restart Home Assistant.

Then go to **Settings → Devices & services → Add integration → Hue-Lite**.
- It asks three things: your home zone, whether to use dimmers and switches, and
  whether to add its Lights dashboard.
- It finds or creates its labels.
- **Configure** changes any of this later.

## Setting up your lights

1. Give each light an **area**.
2. Give it the labels of the routines it should join.

A label counts on the light, its device or its area.

| Label | What it does |
| ----- | ------------ |
| Evening | Joins the evening routine: on before sunset, through the scenes, off at bedtime |
| Wake up | Fades up to Energize at your wake-up time |
| Nightlight | Gets Nightlight instead of Rest overnight and before bed |
| Coming home | Comes on whenever someone gets home |
| First one home | Comes on only for the first person home (when the house was empty), e.g. a bedroom |
| Exclude from lighting | Left out of everything |

Hidden lights, configuration lights and light groups are left out too. Any
other label you give lights becomes a group on the dashboard.

## The Lights dashboard

Reload your browser after setting Hue-Lite up. The first time an admin opens
Home Assistant, Hue-Lite adds a **Lights** dashboard to the sidebar, or uses
one of its own you've already made.
- It's an ordinary dashboard, so you can rename it, move it or make it your
  default.
- If you delete it, it stays deleted. To have it added again, turn **Lights
  dashboard** off and on in Configure.

To make one yourself, create a dashboard and set its raw configuration to:

```yaml
strategy:
  type: custom:hue-lite
```

It rebuilds itself from your areas and labels every time it loads, in this
order:
1. **Whole home**.
2. **Each room.** One block per room, with its own lights inside when it
   has several.
3. **Your label groups**.
4. **The routines**, showing the evening curve, participating lights, and settings.
5. **Your dimmers**, if you use them.

**Each block** is a bar over its scenes:
- Tap the icon to switch the light or room on or off.
- Slide any bar (a single light, a room, Whole home or a label group) to dim
  each light proportionally while keeping it in its scene.
- Hold any bar for Home Assistant's light dialog (colour, warmth and settings
  for a single light, or across all lights in a room or group).
- **Auto** is at the end of the bar. Whole home's shows on only when every
  light is on Auto.
- Tap the name to show or hide the scenes (and individual light sliders in
  multi-light rooms).

Icons and sliders take the colour the bulbs report. Each scene tile shows the
colour it gives, and it's filled and ticked while the lights are in that
scene.

**Two rows of scenes:** by default, each block shows at most two rows. Past
that, the last place is a grey **More** tile that opens the rest (and
closes them again). Under Edit scenes, drag scenes in front of **More** or
behind it (or drag **More** itself) to choose how many show straight away
and which go behind **More**. The colour scenes don't show on a block whose
bulbs are all white (they'd all look the same there); add a colour bulb and
they're back where you had them.

**Edit scenes:**
- Drag a block's scene tiles into another order, or in and out of **More**.
- Hide scenes with their eye.
- Make your own scene with the **+** tile at the end, or change one with its
  pencil. The pencil on a built-in scene starts a copy of it.
- **Reset** puts the built-in scenes back in their usual order, all shown;
  your own stay as they are.

Hue-Lite keeps these, so every phone and browser shows the same. Anyone who
can control lights can edit them; a read-only user can't.

**Your own scenes:**
- Give one a name, an icon and one to eight colours, each with its
  brightness. One colour makes a static scene. More make a dynamic one,
  which drifts between them every 1 to 60 minutes (3 by default).
- **Brightness** dims or brightens every colour together.
- White bulbs get the first colour's nearest white.
- **Try on the lights** shows the colours on that block's lights (up to 500)
  as you pick them. They leave their scene while you do; Save puts them in
  the new one, and Cancel puts them back as they were.
- A new scene shows where you made it: in that room (each of its lights,
  when it has several) and, if you're an admin, on its dimmers. Made from
  Whole home, a label group or a dimmer, it shows just there. Elsewhere it
  starts hidden, and Edit scenes shows it.
- Anyone who can control lights can make them, and change or delete them
  unless they're on lights that person isn't allowed to control. Only an
  admin can change or delete a scene a dimmer steps through, as a dimmer
  works for whoever presses it. A read-only user can't make, change or delete
  scenes.
- Two of your own scenes can't share a name (ignoring case). The built-in
  scenes can't be changed or deleted. There can be up to 50.

![The scene editor: a name, an icon, and colours each with a brightness](docs/images/scene-editor.png)

**Reorder:**
- Drag the rooms into another order. With a finger, hold a moment first; the
  arrow keys work too.
- The order, and which blocks are folded, are each person's own.

**On your other dashboards:**
- Add the **Hue-Lite light** card: Add card → search "Hue-Lite".
- Pick a light, a room or a label group. The card shows that block as it is
  on the Lights dashboard, with the same scenes.

**Home Assistant's own Overview** shows what Natural light and the evening
routine are doing. Hue-Lite's settings are configuration entities, so they're
on the Hue-Lite device page instead.

## How it works

- **Scenes.** Hue's values: the whites (Energize, Cool bright, Read and
  Relax) go to any bulb with colour temperatures as one, as in Hue, so it
  uses its white LEDs. Colour bulbs without get Hue's colours, as do Rest
  and Nightlight, which are warmer than bulbs' whites go. White bulbs get a
  colour temperature, and dimmable bulbs just the brightness.
- **Colour scenes.**

  | Scene | Colours | A step every |
  | ----- | ------- | ------------ |
  | Golden hour | A sunset: gold, amber and deep orange, with coral | 3 minutes |
  | Nebula | Deep blue, periwinkle and violet, with magenta and pink | 2 minutes |
  | Aurora | Green, teal and cyan, with a violet fringe | 2 minutes |
  | Ember | Firelight: deep reds glowing low, orange flaring brighter | 1 minute |
  | Forest | Emerald, leaf green and lime, with golden sunlight | 3 minutes |
  | Moonlight | Dim whites, with pale blue, blush and lavender | 4 minutes |

  - Golden hour, Nebula and Aurora started from colours in Hue's own scenes.
  - A room's colour bulbs show different colours from the scene, each at its
    own brightness, and drift to the next at the scene's pace. White bulbs
    get a matching white.
  - Your own dynamic scenes work the same way, at their own speed.
  - Philips Hue colour bulbs get slightly more vivid versions of most of
    Nebula's and Aurora's colours, some of Ember's and Forest's, and vivid
    colours picked in your own scenes (or when setting a room's colour): the
    same colours, nearer the edge of Hue's gamut C. Other bulbs keep the
    standard gamut.
- **Natural light** follows the sun:
  1. Energize from dawn.
  2. Cool bright by midday.
  3. Relax at sunset.
  4. Rest at night.

  A light stays in it, on or off, until you pick another scene, change the
  light yourself or from an automation, or activate one of Home Assistant's
  own scenes with it.
- **Evening routine:**
  - Before sunset, if someone's home, the Evening lights come on dim and
    brighten. Ones already on, set by hand say, fade from how they are to
    where the routine will be once it's brightened, getting there with it.
  - They wind down through Relax and Rest, then fade out at bedtime.
  - Sun–Thu and Fri & Sat nights each have their own switch and bedtime.
- **Dimming.** Dimming a light in a scene, with its slider or a dimmer's Up
  and Down, keeps it there at that level. Natural light keeps following the
  sun and a colour scene keeps drifting, just dimmer or brighter, until you
  pick a scene again. Dimmed while the evening routine is still brightening,
  a light stays at that level until the routine has caught up, then follows
  it.
- **Lights that drop out.** A light in a scene that comes back after being
  unreachable (a bulb switched off at the wall forgets its colour) gets its
  scene again. So does one that was off when you changed its scene. An
  Evening light (or one on Auto) that was unreachable when the evening
  routine started joins it when it comes back on, while the routine's
  running.
- **Wake up.** The Wake up lights that are off get a sunrise. They start at
  Nightlight's dim red and fade through orange and warm white, reaching
  Energize at your wake-up time. Wake up then lets go of them, leaving them
  on, or, if you choose, turns them off a while later. Until then they're
  on Auto, and lights put on Auto join them. Dimming a light during its
  sunrise stops it there.
- **Coming & going:**
  - When someone gets home (optionally only after dark), the Coming home
    lights that are off come on. So do the First one home lights, if the
    house was empty.
  - Evening lights, and lights on Auto, join the evening routine if it's on,
    except in its last half hour or so before bed. The rest come on in
    Natural light.
  - Getting home in that last stretch or after bedtime, the lights that
    come on light the way for half an hour, then go off. Ones you've
    changed meanwhile stay as they are.
  - Everyone counts as gone once they've been away for two minutes, so a
    phone's location glitching doesn't count. Then every light can go off,
    and lights on Auto that are off come off it (the routines' labels take
    them again next time).
- **Away** (the **Mimic presence** switch, off by default). Once everyone's
  gone, in the evening, from the evening routine's start until bedtime, one
  of the Evening lights switches on every 10 to 30 minutes, or one it
  switched on goes off again, so the house looks lived in. Lights it didn't
  switch on are left alone.
  - It stops when someone gets home, leaving the lights as they are.
  - At bedtime, it turns off the lights it switched on.
- **Auto** is the button at the end of each bar. A light is on Auto while
  wake up or the evening routine has it, or once you put it on Auto.
  - On Auto, it follows both routines whether or not it has their labels.
  - It stays on Auto until you do something to it by hand: switch it on or
    off (from the dashboard, a light's dialog, a dimmer or an automation),
    change it, or pick a scene for it. A bulb coming back after its power
    was cut doesn't count. Lights with the routines' labels are still taken
    by them next time.
  - When everyone's gone out, lights on Auto that are off come off it, so
    the dashboard doesn't show a light that's off as on Auto. Ones still on
    stay on Auto, so bedtime still fades them out.
  - Putting a light on Auto matches it to the routines straight away, even
    if it's on Auto already. It joins whichever routine is running, or goes
    off if neither is.
- **Hue dimmers** control their area, or the lights chosen on the Dimmers
  card.
  - **On** steps through their scenes (at least one): by default Natural
    light and the presets. Quick presses step on even before the bulbs
    report back; after Off, it starts again. On bulbs that can't show colour,
    it skips the built-in colour scenes.
  - **Off** turns the lights off.
  - **Up** and **Down** dim, keeping the lights in their scene. On Philips Hue
    bulbs, Down dims to raw brightness 2 (below Home Assistant's 1% rounding of
    3; raw 1 turned a Signify LCA008 off on ZHA, raw 2 stays lit); other bulbs
    stop around 10%.

- **Hue Tap Dial switches (RDM002, ZHA)** control room and bedside/spot
  lights (not tried on a real Tap Dial).
  - **Button 1** toggles its room lights (the Tap Dial's area, or chosen on
    the Dimmers card) and steps through their scenes on quick presses (or
    always steps when quick-off is turned off).
  - **Button 2** controls chosen bedside/spot lights (none until chosen),
    starting with **Nightlight**, **Rest** and **Relax** by default (`2000 K`
    at raw brightness `2` on Hue White Ambiance bulbs in Nightlight).
  - **Button 3** turns off both Button 1's and Button 2's lights cleanly.
  - **Button 4** turns off every other room in the house, or the whole home
    (configurable on the Dimmers card).
  - **Rotary dial** dims whichever button (room or spot) was pressed most
    recently (`5–30%` per twist); turning up from off wakes into 1%, and
    twisting down at the dimming floor shifts into Button 2's first scene
    (`Nightlight` by default) at 1% (raw brightness `2` on Philips Hue bulbs).

- **Wall switches (SONOFF ZBMINIR2, ZHA)** control their area, or the lights
  chosen on the Dimmers card (keep ZBMINIR2 in **detached relay mode** so
  smart bulbs stay powered; not tried on a real switch).
  - Flipping the switch toggles its lights on (into the first scene) or off.
  - Quick flips within 4 seconds of turning on step through its scenes; when
    only one scene is shown, flipping always toggles cleanly on and off.
- **Restarts.** Hue-Lite picks up where it left off: an evening that's
  started isn't started again, a sunrise carries on to your wake-up time,
  lights lit for a late arrival still go off, and Leaving home still runs if
  everyone went out just before.

The settings are switch, time and number entities on the **Hue-Lite** device,
so automations can use them too. `sensor.hue_lite_light_scenes` shows which
scene each light is in, and lists your own scenes.

## Actions

```yaml
action: hue_lite.apply_preset   # energize, cool_bright, read, relax, rest,
target: {area_id: living_room}  # nightlight, golden_hour, nebula, aurora,
data: {preset: relax}           # ember, forest, moonlight, or one of your own
                                # scenes by name or id (the Light scenes
                                # sensor lists them)
---
action: hue_lite.natural_light  # follow: false takes the lights out instead
target: {label_id: lamps}
---
action: hue_lite.next_scene     # what a dimmer's On button does
target: {area_id: bedroom}
---
action: hue_lite.set_auto       # auto: false takes them off Auto
target: {entity_id: light.hall}
data: {auto: true}
---
action: hue_lite.set_brightness # dims, keeping the lights in their scene
target: {area_id: kitchen}
data: {brightness_pct: 40}
```

With no target, an action uses every light. A user who isn't an admin can
only use it on lights they're allowed to control. In automations, name your
own scenes by their id, which stays the same if a scene is renamed (the
Light scenes sensor lists them).

## Removing Hue-Lite

1. Go to **Settings → Devices & services → Hue-Lite**, open ⋮ and choose
   **Delete**. Hue-Lite forgets its settings and your own scenes; your
   lights stay as they are.
2. Its labels and the Lights dashboard stay. Delete them under
   **Settings → Labels** and **Settings → Dashboards** if you don't want
   them.
3. Remove Hue-Lite in HACS (or delete `custom_components/hue_lite`), then
   restart Home Assistant.

## Limitations

- **Dimmers & switches:** only Hue Dimmer Switches (RWL020, RWL021, RWL022),
  Hue Tap Dial Switches (RDM002) and SONOFF ZBMINIR2 (in detached relay mode)
  paired with ZHA.
- **Restarts:** a wake-up, evening routine or bedtime that fell due while
  Home Assistant was restarting happens once it's back, if that's within 15
  minutes. After a longer outage it's skipped, and the routine's lights are
  left as they are; so are lights lit for a late arrival, and Leaving home
  doesn't run.
- **Dimming from elsewhere:** dimming a light from Home Assistant's browser
  sliders and light dialogs keeps Hue-Lite lights in their scene; automations
  and other external controls still take them out.
- **Light groups** are left out, so their members aren't sent commands twice.
  Use areas or labels instead.

## Development

```bash
pip install -r requirements_test.txt
pytest
```

`tests/harness/index.html` renders the dashboard with a mock Home Assistant.
To use it, serve the repository root, e.g. with
`python3 -m http.server --bind 127.0.0.1`, and open `/tests/harness/`.
[AGENTS.md](AGENTS.md) explains how the code is laid out and how to change it.

## Licence

[MIT](LICENSE). Hue-Lite isn't affiliated with or endorsed by Signify or
Philips Hue. Philips Hue is a trademark of Signify.
