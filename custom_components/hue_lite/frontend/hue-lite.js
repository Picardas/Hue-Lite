// Hue-Lite's Lights dashboard, loaded on every page while Hue-Lite is set up
// (which is also how the dashboard gets added: see the end).
//
// A dashboard strategy (`strategy: {type: custom:hue-lite}`) that builds the
// Lights dashboard from the area and label registries every time it loads, so
// new lights, rooms and labels appear without editing anything. The
// integration tells it which labels drive the routines and its own entity ids
// (websocket `hue_lite/config`). Also defines its cards:
//   custom:hue-lite-light-bar   a light or set of them (slide to dim): tap to toggle,
//                               Auto at the end, hold any bar for its light dialog
//   custom:hue-lite-scene-tile  a scene button (Natural light, a preset, a colour scene
//                               or one of your own) that lights up while its lights are in it
//   custom:hue-lite-rooms       the rooms' lights as collapsible, reorderable blocks,
//                               each headed by a bar over its scenes (and sub-lights)
//   custom:hue-lite-routines    Wake up, Evening, Coming & Going and Away as collapsible blocks
//   custom:hue-lite-dimmers     each Hue dimmer: the lights it controls and its scenes
//   custom:hue-lite-light-card  one block of the Lights dashboard (a light, room or
//                               label group) for any dashboard, in the card picker
//   hue-lite-scene-editor       the dialog for making or changing one of your own scenes
//
// Each room's and light's scenes, your own scenes and the dimmers' settings
// are kept by Hue-Lite and shared by every dashboard (websocket
// `hue_lite/subscribe`); the rest of the layout is each person's own.
//
// Layout: Whole home (fixed at the top, a block that collapses like a room),
// then the rooms card with one block per room (ordered by floor unless you've
// reordered them; multi-light rooms also open an inline drawer of per-lamp
// bars) and one per label you create yourself, then the routines card and,
// with Hue dimmers, the dimmers card. The role labels drive the routines and
// don't get blocks of their own.

(() => {
  const DOMAIN = "hue_lite";
  const HOLD_MS = 500;
  // How long a tap shows before the bulbs report it. A bulb that doesn't
  // answer takes a few seconds to fail; after this the card shows it as it is.
  const PENDING_MS = 5000;
  // The built-in scenes' names and icons (their colours come from Hue-Lite):
  // the presets, then Natural light and the colour scenes, which change over
  // time. Your own scenes come with the shared settings.
  const NATURAL = { id: "natural", name: "Natural", icon: "mdi:theme-light-dark" };
  const PRESETS = [
    { id: "energize", name: "Energize", icon: "mdi:lightning-bolt" },
    { id: "cool_bright", name: "Cool bright", icon: "mdi:white-balance-sunny" },
    { id: "read", name: "Read", icon: "mdi:book-open-variant" },
    { id: "relax", name: "Relax", icon: "mdi:sofa" },
    { id: "rest", name: "Rest", icon: "mdi:candle" },
    { id: "nightlight", name: "Nightlight", icon: "mdi:weather-night" },
  ];
  const COLOUR_SCENES = [
    { id: "golden_hour", name: "Golden hour", icon: "mdi:weather-sunset" },
    { id: "nebula", name: "Nebula", icon: "mdi:creation" },
    { id: "aurora", name: "Aurora", icon: "mdi:aurora" },
    { id: "ember", name: "Ember", icon: "mdi:fire" },
    { id: "forest", name: "Forest", icon: "mdi:pine-tree" },
    { id: "moonlight", name: "Moonlight", icon: "mdi:moon-waning-crescent" },
  ];
  const BUILT_IN = [...PRESETS, ...COLOUR_SCENES];
  const COLOUR_SCENE_IDS = new Set(COLOUR_SCENES.map((s) => s.id));
  // Scene tiles to a row.
  const PER_ROW = 4;
  // The colour modes a bulb that can show colour has (others are white only).
  const COLOUR_MODES = ["hs", "xy", "rgb", "rgbw", "rgbww"];

  // Whether any of these lights can show colour; one that hasn't said (it's
  // unavailable, say) counts as if it can, as when Hue-Lite sends it a scene.
  function mayShowColour(hass, lights) {
    return lights.some((id) => {
      const modes = hass?.states[id]?.attributes.supported_color_modes;
      return !Array.isArray(modes) || modes.some((m) => COLOUR_MODES.includes(m));
    });
  }
  // Your own scenes (kept by Hue-Lite, in the shared settings) have ids like this.
  const isCustom = (id) => id.startsWith("custom_");

  // ---- Registry helpers ----------------------------------------------------

  // Each light's area and the non-excluded lights, from the latest `hue_lite/config`.
  let lightAreas = {};
  let knownLights = null;
  function rememberSetup(setup) {
    if (setup?.areas) lightAreas = setup.areas;
    if (setup?.lights) knownLights = new Set(setup.lights);
    return setup;
  }

  // Until Hue-Lite has said, the light's or its device's own area.
  function areaOf(hass, entity) {
    if (entity.entity_id in lightAreas) return lightAreas[entity.entity_id];
    return entity.area_id || hass.devices?.[entity.device_id]?.area_id || null;
  }

  const lightArea = (hass, id) => areaOf(hass || {}, hass?.entities?.[id] || { entity_id: id });
  const entityName = (hass, id) => hass?.states[id]?.attributes.friendly_name || id;

  // A light's labels with its device's and its area's, which Home Assistant
  // (and so Hue-Lite) counts too.
  function labelsOf(hass, entity) {
    return new Set([
      ...(entity.labels || []),
      ...(hass.devices?.[entity.device_id]?.labels || []),
      ...(hass.areas?.[areaOf(hass, entity)]?.labels || []),
    ]);
  }

  // The lights that take part, as Hue-Lite says (not hidden, not labelled
  // Exclude from lighting, not light groups), with their registry entries.
  function allLights(hass, setup) {
    return (setup.lights || []).filter((id) => hass.states[id]).map((id) => hass.entities?.[id] || { entity_id: id });
  }

  function byName(hass) {
    return (a, b) => entityName(hass, a).localeCompare(entityName(hass, b));
  }

  function sortedAreas(hass) {
    const level = (area) => hass.floors?.[area.floor_id]?.level ?? Number.MAX_SAFE_INTEGER;
    return Object.values(hass.areas || {}).sort((a, b) => level(a) - level(b) || a.name.localeCompare(b.name));
  }

  // ---- Card builders -------------------------------------------------------

  // A light bar, with an Auto button (Hue-Lite's scenes sensor says which
  // lights are on Auto).
  function lightBar(setup, entities, extra = {}) {
    return { type: "custom:hue-lite-light-bar", entities, scenes_entity: setup.entities.light_scenes, ...extra };
  }

  // The built-in scenes, four per row, in their usual order (each room can be
  // set to its own; see the rooms card): the presets, then Natural light
  // (coloured as it is now) and the colour scenes (coloured by their lights).
  // `target` is the action target: {area_id}, {label_id}, {entity_id} or {}
  // for every light.
  function sceneTiles(setup, lights, target) {
    const tile = (extra) => ({
      type: "custom:hue-lite-scene-tile", entities: lights, target, scenes_entity: setup.entities.light_scenes, ...extra,
    });
    return [...PRESETS, NATURAL, ...COLOUR_SCENES].map((s) => (s === NATURAL
      ? tile({ natural: true, natural_entity: setup.entities.natural_light })
      : tile({ preset: s.id, light: setup.presets?.[s.id] })));
  }

  // A block for the rooms card: a bar for its lights, with its icon (and
  // name, or the light's own), heading the block, over their scenes. `show`
  // says where a scene made from it is shown ({layouts, dimmers}): by
  // default, just here.
  function room(setup, id, name, icon, lights, target, show = { layouts: [id], dimmers: [] }) {
    return {
      id,
      show,
      head: lightBar(setup, lights, { name, icon, expandable: true, heading: true }),
      scenes: sceneTiles(setup, lights, target),
    };
  }

  // Whole home's block: every light. Its Auto button only shows on when every
  // light in the house is on Auto, not when some are.
  function wholeHome(setup, lights) {
    // Not "home": an area called Home has that id.
    const block = room(setup, "whole-home", "Whole home", "mdi:home", lights, {});
    block.head.auto_all_only = true;
    return block;
  }

  // Where a scene made in an area is shown: every block of the area (the
  // room's, and each of its lights') and its dimmers.
  function areaShow(setup, area, lights) {
    return {
      layouts: [area, ...lights.map((light) => `${area}|${light}`)],
      dimmers: (setup.dimmers || []).filter((d) => d.area_id && d.area_id === area).map((d) => d.id),
    };
  }

  // An area's block: the room itself (its bar and scenes), with a bar for
  // each light inside when it has more than one.
  function areaBlocks(setup, id, name, icon, lights, target) {
    const show = areaShow(setup, id, lights);
    const block = room(setup, id, name, icon, lights, target, show);
    if (lights.length > 1) {
      block.sub = lights.map((light) => lightBar(setup, [light], { sub: true }));
    }
    return [block];
  }

  function whenOn(toggle, row) {
    return { type: "conditional", conditions: [{ entity: toggle, state: "on" }], row };
  }

  // ---- Views ---------------------------------------------------------------

  function lightIds(hass, lights, pred = () => true) {
    return lights.filter(pred).map((x) => x.entity_id).sort(byName(hass));
  }

  function areaMeta(hass, id) {
    const a = hass.areas?.[id];
    return { id: id || "no-area", name: a?.name || id || "Other", icon: a?.icon || (id ? "mdi:texture-box" : "mdi:lightbulb-question-outline") };
  }

  function labelBlock(hass, setup, lights, id, label) {
    const tagged = lightIds(hass, lights, (x) => labelsOf(hass, x).has(id));
    return tagged.length ? room(setup, `label:${id}`, label?.name || id, label?.icon || "mdi:label-outline", tagged, { label_id: id }) : null;
  }

  function mainView(hass, setup, path) {
    const roleLabels = Object.values(setup.roles);
    const lights = allLights(hass, setup);
    const everything = lightIds(hass, lights);
    // Whole home stays put at the top: a single collapsible block, like a
    // room, with its own saved state and no Rooms toolbar.
    const sections = everything.length ? [{
      type: "grid",
      cards: [{
        type: "custom:hue-lite-rooms",
        rooms: [wholeHome(setup, everything)],
        toolbar: false,
        layout_key: "hue_lite_home",
      }],
    }] : [];

    // Rooms (each light of their own when they have several) and your own
    // labels go in one collapsible, reorderable card; Whole home above stays put.
    const rooms = [];
    for (const area of sortedAreas(hass)) {
      const inArea = lightIds(hass, lights, (x) => areaOf(hass, x) === area.area_id);
      const meta = areaMeta(hass, area.area_id);
      if (inArea.length) rooms.push(...areaBlocks(setup, meta.id, meta.name, meta.icon, inArea, { area_id: area.area_id }));
    }

    // Not "other": an area called Other would have that id too.
    const noArea = lightIds(hass, lights, (x) => !areaOf(hass, x));
    if (noArea.length) {
      const meta = areaMeta(hass, null);
      rooms.push(...areaBlocks(setup, meta.id, meta.name, meta.icon, noArea, { entity_id: noArea }));
    }

    const labels = setup.labels
      .filter((l) => !roleLabels.includes(l.label_id))
      .sort((a, b) => a.name.localeCompare(b.name));
    for (const label of labels) {
      const block = labelBlock(hass, setup, lights, label.label_id, label);
      if (block) rooms.push(block);
    }
    if (rooms.length) {
      sections.push({ type: "grid", column_span: 2, cards: [{ type: "custom:hue-lite-rooms", rooms }] });
    }
    sections.push({ type: "grid", column_span: 3, cards: [routinesCard(setup, path)] });
    // Hue dimmers (when Hue-Lite's using them): which lights each controls, and its scenes.
    if (setup.dimmers?.length && everything.length) {
      sections.push({
        type: "grid",
        column_span: 3,
        cards: [{
          type: "custom:hue-lite-dimmers",
          dimmers: setup.dimmers.map((d) => ({ ...d, area_name: hass.areas?.[d.area_id]?.name })),
          lights: everything,
          scenes: sceneTiles(setup, everything, {}).map((tile) => ({ ...tile, preview: true })),
        }],
      });
    }

    return { title: "Lights", path: "lights", icon: "mdi:lightbulb-group", type: "sections", max_columns: 3, sections };
  }

  // The routines, in one card of collapsible blocks like the rooms, with the
  // Timings & fades link at the end. `setup` is hue_lite/config.
  function routinesCard(setup, path) {
    const e = setup.entities;
    const item = (entity, name) => ({ entity, name });
    const schedule = (s1, l1, t1, n1, s2, l2, t2, n2) => ({
      type: "entities",
      entities: [item(s1, l1), whenOn(s1, item(t1, n1)), item(s2, l2), whenOn(s2, item(t2, n2))],
    });
    const routines = [{
      id: "wake_up", name: "Wake up", icon: "mdi:weather-sunset-up",
      cards: [schedule(e.wake_up_weekdays, "Mon–Fri", e.wake_up_weekday, "Wake at", e.wake_up_weekends, "Sat & Sun", e.wake_up_weekend, "Wake at")],
    }, {
      id: "evening", name: "Evening", icon: "mdi:weather-sunset",
      cards: [schedule(e.evening_weeknights, "Sun–Thu", e.bedtime_weeknight, "Bedtime", e.evening_weekends, "Fri & Sat", e.bedtime_weekend, "Bedtime")],
    }, {
      id: "coming_going", name: "Coming & Going", icon: "mdi:home-import-outline",
      cards: [{
        type: "entities",
        entities: [
          item(e.coming_home_enabled, "Lights on when I arrive"),
          whenOn(e.coming_home_enabled, item(e.coming_home_only_dark, "Only if I arrive after dark")),
          item(e.leaving_home_enabled, "Lights off when everyone leaves"),
        ],
      }],
    }, {
      id: "away", name: "Away", icon: "mdi:shield-home-outline",
      cards: [{ type: "entities", entities: [item(e.mimic_presence, "Lights on and off in the evening while nobody's home")] }],
    }];
    const footer = [{
      type: "heading", heading: "Timings & fades", heading_style: "subtitle", icon: "mdi:tune-variant",
      tap_action: { action: "navigate", navigation_path: `/${path}/settings` },
    }];
    return { type: "custom:hue-lite-routines", routines, footer, entities: e, roles: setup.roles, lights: setup.lights };
  }

  // Text as it is in Markdown: its punctuation can't make links or formatting.
  const markdownText = (text) => text.replace(/[\\`*_{}[\]()<>#+\-.!|~]/g, "\\$&");

  function howItWorks(setup) {
    const label = (role) => markdownText(setup.labels.find((l) => l.label_id === setup.roles[role])?.name || role);
    return [
      `**Natural light** is a scene that follows the sun: Energize from dawn, Energize to Cool bright through the morning, Cool bright from midday, Cool bright to Relax over the last 90 minutes before sunset, Relax to Rest after sunset, and Rest overnight (lights labelled *${label("nightlight")}*: Nightlight). Lights stay in it until you pick another scene, change them yourself or from an automation, or use one of your own scenes on them.`,
      "",
      "**Colour scenes**: Golden hour, Nebula, Aurora, Ember, Forest and Moonlight spread their colours across a room's colour bulbs, each at its own brightness, and drift between them at their own pace: a step every minute for Ember, every two for Nebula and Aurora, every three for Golden hour and Forest, and every four for Moonlight.",
      "",
      "**Your own scenes**: Edit scenes under any room's scenes, then the + tile at the end, makes one: one colour (static) or up to eight, each at its own brightness, drifting at their own speed. Try on the lights shows the colours on the room's lights as you pick them. The pencil on a tile changes one of yours, or starts a copy of a built-in scene. A new scene shows in the room it was made in and on its dimmers; elsewhere Edit scenes shows it.",
      "",
      "**Auto**: the button at the end of a light's or room's bar. On Auto, a light follows wake up and the evening routine whether or not it has their labels, until you switch it on or off, change it or pick a scene for it. Put on Auto (even again), it matches them straight away: on with whichever is running, off if neither is. Lights a routine has show as on Auto too. When everyone's gone out, lights on Auto that are off come off it; the routines' labels take them again next time.",
      "",
      `**Wake up**: on the days it's on (Mon–Fri and Sat & Sun each have a switch and a time), lights labelled *${label("wake_up")}* that are off get a sunrise: from Nightlight's dim red through orange and warm white to Energize, reaching full brightness *at* your wake-up time. Wake up then lets go of them, leaving them on, or turns them off a while later if you choose. Until then they're on Auto.`,
      "",
      `**Evening routine**: on the nights it's on (Sun–Thu and Fri & Sat each have a switch and a bedtime), before sunset, lights labelled *${label("evening")}* come on dim (if someone's home; ones already on fade from how they are instead), brighten to Cool bright, wind down through Relax to Rest before bed (*${label("nightlight")}* lights go to Nightlight for the last stretch) and fade out at bedtime. Picking a scene for a light, Natural light included, takes it out of the routine for the night.`,
      "",
      `**Coming & Going**: when someone gets home (optionally only after dark), lights labelled *${label("coming_home")}* that are off come on, and so do lights labelled *${label("first_home")}* if the house was empty. Evening lights join the evening routine if it's on, except in its last half hour or so before bed, so they don't go off again soon after; the rest come on in Natural light. Getting home in that last stretch or after bedtime, they light the way for half an hour, then go off (unless you've changed them). When everyone's been gone two minutes, every light can go off.`,
      "",
      `**Away**: once everyone's been gone two minutes, in the evening (from the evening routine's start until bedtime), one of the *${label("evening")}* lights switches on every 10 to 30 minutes, or one it switched on goes off again, so the house looks lived in. Lights it didn't switch on are left alone. It stops when someone gets home and turns its lights off at bedtime.`,
      "",
      "**Dimming & colour**: slide any light or room to dim while keeping it in its scene (Natural light keeps following the sun, a colour scene keeps drifting). Hold any bar for its light dialog (colour and warmth). Dimming a light during its wake-up stops its sunrise there.",
      "",
      "**Hue dimmers, Tap Dials & wall switches** control the lights in their area, or the ones chosen on the Dimmers card: a Hue dimmer's On steps through its scenes, Off turns them off, and Up/Down dim them; a SONOFF ZBMINIR2 wall switch (in detached relay mode) toggles them on and off, with quick flips within 4 seconds stepping scenes; a Hue Tap Dial (RDM002) toggles Button 1 (room) and Button 2 (bedside/spot, Nightlight by default), Button 3 turns both off, Button 4 turns off the rest of the house (or whole home), and its rotary dial dims whichever button was used last—waking from off or twisting Down at 1% into Nightlight at raw brightness 2.",
      "",
      `**Adding a light**: give it an area, and the labels for the routines it should join (on the light, its device or its area). It appears here on the next reload. To keep a light out of all of this (e.g. one run by its own motion sensor), give it the *${label("exclude")}* label.`,
    ].join("\n");
  }

  function settingsSection(heading, icon, entities) {
    return { type: "grid", cards: [{ type: "heading", heading, icon }, { type: "entities", entities }] };
  }

  function settingsView(setup, path) {
    const e = setup.entities;
    return {
      title: "Timings & fades",
      path: "settings",
      icon: "mdi:tune-variant",
      type: "sections",
      max_columns: 3,
      subview: true,
      back_path: `/${path}/lights`,
      sections: [
        settingsSection("Wake up", "mdi:weather-sunset-up", [
          { entity: e.wake_up_fade_minutes, name: "Fade in" },
          { entity: e.wake_up_auto_off, name: "Turn wake-up lights off" },
          whenOn(e.wake_up_auto_off, { entity: e.wake_up_off_after_minutes, name: "After wake-up time" }),
        ]),
        settingsSection("Evening routine", "mdi:weather-sunset", [
          { entity: e.evening_start_before_sunset, name: "Start before sunset" },
          { entity: e.evening_brighten_minutes, name: "Brighten over" },
          { entity: e.evening_wind_down_minutes, name: "Wind down before bed" },
          { entity: e.evening_nightlight_minutes, name: "Nightlight before bed" },
          { entity: e.bedtime_fade_minutes, name: "Fade out at bedtime" },
        ]),
        {
          type: "grid",
          cards: [
            { type: "heading", heading: "How it works", icon: "mdi:information-outline" },
            { type: "markdown", content: howItWorks(setup) },
          ],
        },
      ],
    };
  }

  class HueLiteStrategy extends HTMLElement {
    static async generate(config, hass) {
      const setup = await loadSetup(hass, true).catch(() => null);
      if (!setup) {
        // While Home Assistant's starting, Hue-Lite may not be set up yet.
        // Home Assistant builds the dashboard again once it's started, by
        // which time it is, so there's no need to wait for it here.
        const starting = hass.config?.state !== "RUNNING";
        return {
          views: [{
            title: "Lights",
            cards: [{
              type: "markdown",
              content: starting ? "Hue-Lite is starting…" : "Hue-Lite isn't set up. Add it in **Settings → Devices & services**.",
            }],
          }],
        };
      }
      // The dashboard's own path, for the links between its views.
      const path = window.location.pathname.split("/")[1] || "lovelace";
      return { views: [mainView(hass, setup, path), settingsView(setup, path)] };
    }
  }

  // ---- Colours -------------------------------------------------------------

  // How a light's colour shows on its icon, its slider and its scene's tile,
  // as Home Assistant's own light dialog shows it: the RGB colour the bulb
  // reports (Hue-Lite works out a scene's the same way), with pale colours
  // made at least 40% saturated so they show, and near-whites a light grey.
  // Lights with no colour show as amber, Home Assistant's for a light that's on.
  const AMBER = [255, 193, 7];

  function shownColour(rgb) {
    if (!Array.isArray(rgb)) return AMBER;
    // To hue (degrees), saturation (0–1) and value (0–255), and back.
    const [r, g, b] = rgb;
    let v = Math.max(r, g, b);
    const c = v - Math.min(r, g, b);
    const sector = c && (v === r ? (g - b) / c : v === g ? 2 + (b - r) / c : 4 + (r - g) / c);
    const h = 60 * (sector < 0 ? sector + 6 : sector);
    let s = v && c / v;
    if (s < 0.1) v = 225;
    else if (s < 0.4) s = 0.4;
    const channel = (n) => {
      const k = (n + h / 60) % 6;
      return Math.round(v - v * s * Math.max(Math.min(k, 4 - k, 1), 0));
    };
    return [channel(5), channel(3), channel(1)];
  }

  const average = (rgbs) => [0, 1, 2].map((i) => rgbs.reduce((sum, c) => sum + c[i], 0) / rgbs.length);

  // The colour of these lights (their average), as shown.
  function lightsColour(states) {
    const rgbs = states.map((s) => s.attributes.rgb_color).filter(Array.isArray);
    return shownColour(rgbs.length ? average(rgbs) : null);
  }

  // How a scene tile looks, from its scene's colours (as shown): a tint that
  // runs through them, a fill for while it's on, a swatch, and the ink that
  // reads on the fill and swatch (white on dark ones like Nebula's).
  function sceneLook(rgbs) {
    const colours = (rgbs?.length ? rgbs : [null]).map(shownColour);
    if (colours.length === 1) colours.push(colours[0]);
    const last = colours.length - 1;
    const stops = (alpha, upTo) =>
      colours.map((c, i) => `rgba(${c}, ${alpha(i / last).toFixed(2)}) ${Math.round((i / last) * upTo)}%`).join(", ");
    const luminance = average(colours).reduce((sum, c, i) => sum + [0.2126, 0.7152, 0.0722][i] * (c / 255) ** 2.2, 0);
    return {
      "--tint": `linear-gradient(115deg, ${stops((f) => 0.32 - 0.28 * f, 85)})`,
      "--fill": `linear-gradient(115deg, ${stops((f) => 1 - 0.25 * f, 100)})`,
      "--swatch": `radial-gradient(circle at 35% 30%, rgba(255, 255, 255, 0.55), transparent 60%),
        conic-gradient(from 200deg, ${[...colours, colours[0]].map((c) => `rgb(${c})`).join(", ")})`,
      "--ink": luminance < 0.18 ? "#fff" : "rgba(0, 0, 0, 0.87)",
    };
  }

  // ---- Shared card bits ----------------------------------------------------

  // The round icon used by the light bars and the scene tiles.
  const CIRCLE_CSS = `
    .circle { --mdc-icon-size: 24px; width: 36px; height: 36px; border-radius: 50%; flex: none;
              display: flex; align-items: center; justify-content: center; transition: background-color 180ms, color 180ms;
              background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.05); color: var(--state-inactive-color, var(--secondary-text-color)); }`;

  // A focus ring for keyboard use only, not left behind by a tap.
  const FOCUS_CSS = `
    [tabindex]:focus { outline: none; }
    [tabindex]:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }`;

  // Click, Enter or Space (not bubbling up to whatever holds `el`).
  function onActivate(el, fn) {
    el.addEventListener("click", (ev) => { ev.stopPropagation(); fn(); });
    el.addEventListener("keydown", (ev) => {
      if (ev.target === el && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); ev.stopPropagation(); fn(); }
    });
  }

  // Calls `onHold` after HOLD_MS without moving; returns whether the last
  // press was a hold, so the click that follows it can be ignored.
  function onHold(el, onHold) {
    let timer = null;
    let start = null;
    let held = false;
    const cancel = () => { clearTimeout(timer); timer = null; };
    el.addEventListener("pointerdown", (ev) => {
      held = false;
      start = { x: ev.clientX, y: ev.clientY };
      cancel();
      timer = setTimeout(() => { held = true; timer = null; onHold(); }, HOLD_MS);
    });
    el.addEventListener("pointermove", (ev) => {
      if (start && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > 10) cancel();
    });
    for (const type of ["pointerup", "pointerleave", "pointercancel"]) el.addEventListener(type, cancel);
    el.addEventListener("contextmenu", (ev) => ev.preventDefault());
    return () => { const was = held; held = false; return was; };
  }

  // Whether any of these entities' states changed since the card last looked.
  // Home Assistant hands out a new hass on every state change in the house,
  // but replaces a state object only when that entity changes, so comparing
  // the objects is enough to skip redrawing for everything else.
  function statesChanged(card, hass, ids) {
    const seen = card._seen;
    if (!seen || seen.length !== ids.length) {
      card._seen = ids.map((id) => hass.states[id]);
      return true;
    }
    let changed = false;
    for (let i = 0; i < ids.length; i++) {
      const state = hass.states[ids[i]];
      if (state !== seen[i]) {
        seen[i] = state;
        changed = true;
      }
    }
    return changed;
  }

  // Base for the light bar and scene tile: config, hass and one-off rendering
  // into a shadow root.
  class HueLiteCard extends HTMLElement {
    setConfig(config) {
      this._validate(config);
      this._config = config;
      this._seen = null;
      this._watchIds = null;
      this._root = this._root || this.attachShadow({ mode: "open" });
      this._render();
      this._update();
    }

    _validate(config) {
      if (!Array.isArray(config.entities) || !config.entities.length) throw new Error("entities must be a non-empty list of lights");
    }

    getGridOptions() {
      return { columns: "full", rows: "auto" };
    }

    set hass(hass) {
      this._hass = hass;
      const ids = (this._watchIds = this._watchIds || this._watching());
      if (statesChanged(this, hass, ids)) this._update();
    }

    // The entities this card shows.
    _watching() {
      return this._config.entities;
    }

    _update() {}

    _states() {
      return this._config.entities.map((id) => this._hass?.states[id]).filter(Boolean);
    }
  }

  // ---- Light bar -----------------------------------------------------------

  // One bar for a single light or a set (Whole home, a label group): tap to
  // toggle; a single light's slider dims it and holding it opens Home
  // Assistant's light dialog (colour wheel, colour temperature). A set has no
  // slider: one brightness for lights in different scenes would flatten
  // them. The icon (`icon`, or a bulb) and the slider take the
  // lights' own colour, so they follow what Auto and the scenes do to them. With
  // `scenes_entity`, an Auto button at the end puts the lights on Auto
  // (following the routines) or takes them off it; on a set it shows when only
  // some are on Auto (unless `auto_all_only`, as Whole home is), and a tap
  // sets them all.
  // With `expandable` the bar opens onto what's under it (a room's scenes and
  // lights, or a light's scenes): the icon toggles, and tapping the rest of
  // it (the name has a chevron) sends `hue-lite-expand`, for the card holding
  // it to open or close; setting `expanded` turns the chevron. `heading`
  // gives a room's bar its larger name.
  const SLIDER_CSS = `
    input[type="range"] { -webkit-appearance: none; appearance: none; flex: 1; min-width: 60px; height: 36px; margin: 0;
                          background: transparent; cursor: pointer; touch-action: pan-y; --pct: 0%; --fill: var(--light-rgb, var(--primary-color)); }
    input[type="range"]::-webkit-slider-runnable-track { height: 12px; border-radius: 6px;
      background: linear-gradient(to right, rgb(var(--fill)) var(--pct), rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.12) var(--pct)); }
    input[type="range"]::-moz-range-track { height: 12px; border-radius: 6px; background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.12); }
    input[type="range"]::-moz-range-progress { height: 12px; border-radius: 6px; background: rgb(var(--fill)); }
    input[type="range"]::-webkit-slider-thumb { -webkit-appearance: none; width: 20px; height: 20px; margin-top: -4px; border-radius: 50%;
      background: #fff; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.35); }
    input[type="range"]::-moz-range-thumb { width: 20px; height: 20px; border: none; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.35); }`;

  class HueLiteLightBar extends HueLiteCard {
    getCardSize() {
      return 2;
    }

    get _single() {
      return this._config.entities.length === 1;
    }

    _watching() {
      return [...this._config.entities, this._config.scenes_entity].filter(Boolean);
    }

    _call(service, data, entities = this._config.entities) {
      this._hass.callService("light", service, data, { entity_id: entities });
    }

    // How many of the bar's lights are on Auto, of how many could be: an
    // unavailable light can't be put on it, so it would leave a room's Auto
    // never all on, and a tap never taking the room off it.
    _auto() {
      const auto = this._hass?.states[this._config.scenes_entity]?.attributes.auto || [];
      const lights = this._states().filter((s) => s.state !== "unavailable").map((s) => s.entity_id);
      const on = lights.filter((id) => auto.includes(id)).length;
      return { on, of: lights.length, all: on > 0 && on === lights.length };
    }

    set expanded(open) {
      this._open = open;
      if (!this._el) return;
      this._el.card.classList.toggle("collapsed", !open);
      this._el.card.setAttribute("aria-expanded", String(open));
    }

    _render() {
      const expandable = Boolean(this._config.expandable);
      const sub = Boolean(this._config.sub);
      this._root.innerHTML = `
        <style>
          ${CIRCLE_CSS}
          ${FOCUS_CSS}
          ${SLIDER_CSS}
          :host { --light-rgb: ${AMBER}; }
          ha-card { height: 72px; box-sizing: border-box; padding: 0 12px; display: flex; align-items: center; gap: 12px;
                    cursor: pointer; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none;
                    -webkit-tap-highlight-color: transparent; }
          ha-card.sub { height: 52px; padding: 0 10px; background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.03); box-shadow: none; }
          ha-card.unavailable { opacity: 0.5; }
          .light { width: 40px; height: 40px; }
          .sub :is(.light, .auto) { width: 32px; height: 32px; --mdc-icon-size: 20px; }
          ha-card.on .light { background: rgba(var(--light-rgb), 0.25); color: rgb(var(--light-rgb)); }
          .text { flex: 0 1 38%; min-width: 0; }
          .name { display: flex; align-items: center; gap: 2px; font-size: 14px; font-weight: 500; line-height: 20px;
                  color: var(--primary-text-color); }
          .heading .name { font-size: 16px; }
          .sub .name { font-size: 13px; }
          .name span, .state { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
          .state { font-size: 12px; line-height: 16px; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
          .dragging-pct .state { color: var(--primary-text-color); font-weight: 600; }
          .chev { --mdc-icon-size: 20px; flex: none; color: var(--secondary-text-color); transition: transform 180ms; }
          .collapsed .chev { transform: rotate(-90deg); }
          ha-card:not(.on) input[type="range"] { --fill: 150, 150, 150; }
          .sub input[type="range"] { height: 28px; }
          .sub input[type="range"]::-webkit-slider-runnable-track { height: 8px; }
          .sub input[type="range"]::-webkit-slider-thumb { width: 16px; height: 16px; }
          .sub input[type="range"]::-moz-range-track, .sub input[type="range"]::-moz-range-progress { height: 8px; }
          .sub input[type="range"]::-moz-range-thumb { width: 16px; height: 16px; }
          .auto { width: 40px; height: 40px; cursor: pointer; --mdc-icon-size: 22px; }
          .auto.some { background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.1); color: var(--primary-color); }
          .auto.all { background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.25); color: var(--primary-color); }
        </style>
        <ha-card class="${this._config.heading ? "heading" : ""} ${sub ? "sub" : ""}" role="button" tabindex="0">
          <div class="circle light"${expandable ? ` role="button" tabindex="0"` : ""}><ha-icon></ha-icon></div>
          <div class="text">
            <div class="name"><span></span>${expandable ? `<ha-icon class="chev" icon="mdi:chevron-down"></ha-icon>` : ""}</div>
            <div class="state"></div>
          </div>
          <input type="range" min="1" max="100" step="1">
          ${this._config.scenes_entity ? `<div class="circle auto" role="button" tabindex="0"><ha-icon icon="mdi:brightness-auto"></ha-icon></div>` : ""}
        </ha-card>`;

      const $ = (sel) => this._root.querySelector(sel);
      this._el = {
        card: $("ha-card"), light: $(".light"), icon: $(".light ha-icon"), name: $(".name span"), state: $(".state"),
        slider: $("input"), auto: $(".auto"),
      };
      const { card, light, slider, auto } = this._el;
      const which = this._single ? "on or off" : "all on or off";
      card.title = `${expandable ? `Tap to show or hide ${this._single ? "its" : "the room's"} scenes` : `Tap to switch ${which}`}, hold for colour`;
      if (expandable) light.title = `Switch ${which}`;

      if (auto) {
        auto.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        onActivate(auto, () => {
          this._hass.callService(DOMAIN, "set_auto", { auto: !this._auto().all }, { entity_id: this._config.entities });
        });
      }

      // Tap toggles (or opens scenes when expandable); holding opens Home
      // Assistant's light dialog (directly for one light, or for the group).
      const wasHold = onHold(card, () => {
        if (this._single) {
          this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: this._config.entities[0] }, bubbles: true, composed: true }));
        } else {
          openGroupMoreInfo(this, this._config.entities, this._el.name.textContent);
        }
      });
      const toggle = () => {
        if (!wasHold()) this._toggle();
      };
      if (expandable) {
        onActivate(light, toggle);
        onActivate(card, () => {
          if (!wasHold()) this.dispatchEvent(new CustomEvent("hue-lite-expand", { bubbles: true, composed: true }));
        });
        this.expanded = this._open ?? true;
      } else {
        onActivate(card, toggle);
      }

      if (slider) {
        slider.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        slider.addEventListener("click", (ev) => ev.stopPropagation());
        slider.addEventListener("input", () => {
          this._dragging = Number(slider.value);
          this._update();
        });
        slider.addEventListener("change", () => {
          const pct = Number(slider.value);
          this._hass.callService(DOMAIN, "set_brightness", { brightness_pct: pct }, { entity_id: this._config.entities });
          clearTimeout(this._dragged?.timer);
          this._dragged = { pct, seen: this._states(), timer: setTimeout(() => { this._dragged = null; this._update(); }, PENDING_MS) };
          this._dragging = null;
          this._update();
        });
      }
    }

    _toggle() {
      const states = this._states();
      if (this._unavailable(states)) return;
      const on = !(this._pending?.on ?? states.some((s) => s.state === "on"));
      this._settle();
      clearTimeout(this._dragged?.timer);
      this._dragged = null;
      const seen = new Map(states.map((s) => [s.entity_id, s]));
      this._pending = { on, seen, timer: setTimeout(() => { this._settle(); this._update(); }, PENDING_MS) };
      this._call(on ? "turn_on" : "turn_off", {});
      this._update();
    }

    _settle() {
      clearTimeout(this._pending?.timer);
      this._pending = null;
    }

    disconnectedCallback() {
      this._settle();
      clearTimeout(this._dragged?.timer);
      this._dragged = null;
    }

    _unavailable(states) {
      return states.every((s) => s.state === "unavailable");
    }

    _update() {
      if (!this._el || !this._hass) return;
      const { card, icon, name, state, slider } = this._el;
      const states = this._states();
      const on = states.filter((s) => s.state === "on");
      const brightness = on.map((s) => s.attributes.brightness).filter((b) => typeof b === "number");
      const pct = brightness.length ? Math.max(1, Math.round((brightness.reduce((a, b) => a + b, 0) / brightness.length / 255) * 100)) : 0;
      const single = this._single ? states[0] : undefined;
      const unavailable = this._unavailable(states);
      const reported = this._pending && states.some((s) => s !== this._pending.seen.get(s.entity_id));
      if (reported && this._pending.on === on.length > 0) this._settle();
      const pending = this._pending;
      if (this._dragged && states.some((s, i) => s !== this._dragged.seen[i])) {
        clearTimeout(this._dragged.timer);
        this._dragged = null;
      }
      const dragged = pending ? null : this._dragging ?? this._dragged?.pct;

      card.classList.toggle("on", pending ? pending.on : on.length > 0 || dragged != null);
      card.classList.toggle("unavailable", unavailable);
      card.classList.toggle("dragging-pct", dragged != null);
      card.style.setProperty("--light-rgb", lightsColour(on).join(", "));
      icon.setAttribute("icon", this._config.icon || (!this._single ? "mdi:lightbulb-group"
        : single?.attributes.icon || (on.length ? "mdi:lightbulb" : "mdi:lightbulb-outline")));
      name.textContent = this._config.name || single?.attributes.friendly_name || "Lights";
      state.textContent = unavailable ? "Unavailable"
        : pending ? (pending.on ? "Turning on…" : "Turning off…")
        : dragged != null ? `${dragged}%`
        : this._single ? (on.length ? `${pct}%` : "Off")
        : on.length ? (pct ? `${on.length} of ${states.length} on · ${pct}%` : `${on.length} of ${states.length} on`)
        : `All ${states.length} off`;

      if (slider) {
        slider.disabled = unavailable;
        slider.setAttribute("aria-label", `Brightness of ${name.textContent}`);
        if (this._dragging != null) {
          slider.style.setProperty("--pct", `${this._dragging}%`);
        } else if (this._root.activeElement !== slider || dragged != null) {
          const shown = dragged ?? (pending?.on === false ? 0 : on.length ? pct : 0);
          slider.value = shown || 1;
          slider.style.setProperty("--pct", `${shown}%`);
        }
      }

      if (this._el.auto) {
        const { on: onAuto, of, all } = this._auto();
        const some = onAuto > 0 && !all && !this._config.auto_all_only;
        this._el.auto.classList.toggle("all", all);
        this._el.auto.classList.toggle("some", some);
        this._el.auto.setAttribute("aria-pressed", all ? "true" : some ? "mixed" : "false");
        this._el.auto.title = (all ? "On Auto" : onAuto ? `${onAuto} of ${of} on Auto` : "Not on Auto")
          + ": following wake up and the evening routine. Tap to " + (all ? "stop." : "start.");
      }
      this._syncGroupDialog?.();
    }
  }

  // ---- Scene tile ----------------------------------------------------------

  // Natural light's phases, as its tile shows them.
  const PHASES = { night: "Night", sunrise: "Sunrise", morning: "Morning", day: "Day", sunset: "Sunset", evening: "Evening" };

  // The tile last tapped for each target (as JSON), shown as picked until
  // its lights report the scene; tapping another for the same lights clears it.
  const pickedTiles = new Map();

  // A scene button: a small upright tile (the scene's swatch above its name),
  // tinted with the scene's colours. Tap to put the lights in that scene.
  // Filled with them and ticked while every light that's on is in it and not
  // on Auto (which shows on the Auto button instead), and straight away when
  // tapped, until the lights report it (or PENDING_MS passes).
  //   {natural: true, natural_entity, entities, target, scenes_entity}   Natural light
  //   {preset: id, light, entities, target, scenes_entity}               a preset or colour scene
  //   {preset: id, name, icon, light, ...}                               one of your own
  // Natural light's tile takes its colour and phase from `natural_entity`, as
  // it is now; the others' colours are their `light` ({rgb_colors}).
  // `scenes_entity` says which scene each light is in (attributes `scenes` and
  // `auto`); `target` is passed to the actions: {area_id}, {label_id},
  // {entity_id} or {} for all. With `preview` it only shows the scene (a
  // dimmer's): a tap does nothing, and it's never ticked.
  class HueLiteSceneTile extends HueLiteCard {
    _validate(config) {
      super._validate(config);
      this._scene = config.natural ? NATURAL : BUILT_IN.find((p) => p.id === config.preset)
        || (config.name && { id: config.preset, name: config.name, icon: config.icon || "mdi:palette" });
      if (!this._scene) throw new Error(`unknown preset ${config.preset}`);
    }

    getCardSize() {
      return 2;
    }

    getGridOptions() {
      return { columns: 3, rows: 2, min_columns: 3 };
    }

    // The scene's id, name and icon.
    get scene() {
      return this._scene;
    }

    // The scene's colours (Natural light's as it is now), as sceneLook takes them.
    sceneColours() {
      if (!this._config.natural) return this._config.light?.rgb_colors;
      return [this._hass?.states[this._config.natural_entity]?.attributes.rgb_color].filter(Array.isArray);
    }

    // A preview (a dimmer's) shows only the scene, so only Natural light's
    // colour and phase change it, not its lights.
    _watching() {
      if (this._config.preview) return [this._config.natural_entity].filter(Boolean);
      return [...this._config.entities, this._config.scenes_entity, this._config.natural_entity].filter(Boolean);
    }

    _selected() {
      if (this._config.preview) return false;
      const on = this._states().filter((s) => s.state === "on");
      const { scenes = {}, auto = [] } = this._hass.states[this._config.scenes_entity]?.attributes || {};
      return on.length > 0 && on.every((s) => scenes[s.entity_id] === this._scene.id && !auto.includes(s.entity_id));
    }

    _render() {
      this._root.innerHTML = `
        <style>
          ${CIRCLE_CSS}
          ${FOCUS_CSS}
          :host { --card-bg: var(--ha-card-background, var(--card-background-color, #fff)); }
          ha-card { height: 100%; box-sizing: border-box; position: relative; display: flex; flex-direction: column;
                    align-items: center; justify-content: center; gap: 4px; padding: 8px 4px; text-align: center;
                    cursor: pointer; user-select: none; -webkit-tap-highlight-color: transparent; overflow: hidden;
                    background: var(--tint, none), var(--card-bg); }
          .circle { background: var(--swatch); color: var(--ink); }
          .text { max-width: 100%; }
          .name, .now { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
          .name { font-size: 12px; font-weight: 500; line-height: 16px; color: var(--primary-text-color); }
          .now { font-size: 11px; line-height: 14px; color: var(--secondary-text-color); }
          .now:empty { display: none; }
          .check { display: none; position: absolute; top: 6px; right: 6px; --mdc-icon-size: 18px; }
          ha-card.on { background: var(--fill), var(--card-bg); }
          ha-card.on .circle { background: rgba(255, 255, 255, 0.3); }
          ha-card.on :is(.name, .now, .check) { color: var(--ink); }
          ha-card.on .check { display: block; }
        </style>
        <ha-card role="button" tabindex="0">
          <div class="circle"><ha-icon></ha-icon></div>
          <div class="text"><div class="name"></div><div class="now"></div></div>
          <ha-icon class="check" icon="mdi:check-circle"></ha-icon>
        </ha-card>`;
      // Your own scenes' names are anyone's text: never HTML.
      this._root.querySelector(".circle ha-icon").setAttribute("icon", this._scene.icon);
      this._root.querySelector(".name").textContent = this._scene.name;
      this._card = this._root.querySelector("ha-card");
      this._now = this._root.querySelector(".now");
      this._colours = null;
      onActivate(this._card, () => {
        if (this._config.preview) return;
        const target = this._config.target || {};
        if (this._config.natural) this._hass.callService(DOMAIN, "natural_light", {}, target);
        else this._hass.callService(DOMAIN, "apply_preset", { preset: this._scene.id }, target);
        const key = JSON.stringify(target);
        const last = pickedTiles.get(key);
        last?._settle();
        last?._update();
        this._pickedKey = key;
        pickedTiles.set(key, this);
        this._picked = setTimeout(() => { this._settle(); this._update(); }, PENDING_MS);
        this._update();
      });
    }

    // Stop showing a tap: the tile shows the lights as they are.
    _settle() {
      clearTimeout(this._picked);
      this._picked = null;
      if (this._pickedKey && pickedTiles.get(this._pickedKey) === this) pickedTiles.delete(this._pickedKey);
    }

    disconnectedCallback() {
      this._settle();
    }

    _update() {
      if (!this._card || !this._hass) return;
      // Natural light's tile shows where it is now: its colour and phase. The
      // look is only worked out again when the colours change (not whenever
      // the sensor's written, which is on every scene change).
      const now = this._config.natural ? this._hass.states[this._config.natural_entity] : undefined;
      const colours = String(now ? now.attributes.rgb_color : this._config.light?.rgb_colors);
      if (colours !== this._colours) {
        this._colours = colours;
        for (const [name, value] of Object.entries(sceneLook(this.sceneColours()))) this._card.style.setProperty(name, value);
      }
      this._now.textContent = (now && PHASES[now.state]) || "";
      const actual = this._selected();
      if (actual) this._settle();
      const selected = actual || Boolean(this._picked);
      this._card.classList.toggle("on", selected);
      this._card.setAttribute("aria-pressed", String(selected));
      this._card.title = selected ? `${this._scene.name} (current)` : this._scene.name;
    }
  }

  // ---- Collapsible blocks (rooms and routines) -----------------------------

  // How each person has their dashboard, saved per signed-in user in Home
  // Assistant's frontend storage (so it follows you across devices),
  // falling back to this browser: the blocks' order and which are collapsed.
  // Lists of ids only: anything else (a damaged layout) is dropped.
  async function loadLayout(hass, key) {
    let saved;
    try {
      saved = (await hass.callWS({ type: "frontend/get_user_data", key }))?.value;
    } catch (err) { /* fall through */ }
    if (!saved) {
      try { saved = JSON.parse(localStorage.getItem(key)); } catch (err) { /* none */ }
    }
    const ids = (list) => (Array.isArray(list) ? list.filter((id) => typeof id === "string") : []);
    return { order: ids(saved?.order), collapsed: ids(saved?.collapsed) };
  }

  function saveLayout(hass, key, layout) {
    try { localStorage.setItem(key, JSON.stringify(layout)); } catch (err) { /* private mode */ }
    hass.callWS({ type: "frontend/set_user_data", key, value: layout }).catch(() => {});
  }

  const BLOCKS_CSS = `
    :host { display: block; }
    h2 { margin: 0; font-size: 16px; font-weight: 500; color: var(--primary-text-color); }
    .blocks { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(320px, 100%), 1fr)); gap: 16px; align-items: start; }
    .body { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }
    .collapsed .body { display: none; }
    .chev { --mdc-icon-size: 22px; color: var(--secondary-text-color); transition: transform 180ms; flex: none; }
    .collapsed .chev { transform: rotate(-90deg); }
    ${FOCUS_CSS}`;

  // A card of collapsible blocks, each a heading above a body that folds away.
  // Which blocks are collapsed is saved per user under the card's
  // `layout_key`, or the class's `layoutKey`. Subclasses render the blocks
  // (their headings calling `_toggleCollapsed`), show on a heading whether
  // its block is open (`_showOpen`), and can redraw from the states of the
  // entities they're `_watching` (`_update`). One with `_sharedChanged` is
  // told whenever the shared settings change.
  class CollapsibleBlocks extends HueLiteCard {
    setConfig(config) {
      this._layout = this._layout || { order: [], collapsed: [] };
      this._blocks = new Map();
      this._children = [];
      super.setConfig(config);
      this._arrange();
      if (this._hass && !this._loaded) this._load();
    }

    set hass(hass) {
      const first = !this._hass;
      this._hass = hass;
      if (!this._loaded) this._load();
      if (first && this._sharedChanged) watchShared(hass, this);
      // The cards inside skip redrawing themselves when their own states haven't changed.
      for (const child of this._children) child.hass = hass;
      super.hass = hass;
    }

    connectedCallback() {
      if (this._hass && this._sharedChanged) watchShared(this._hass, this);
    }

    disconnectedCallback() {
      shared.cards.delete(this);
    }

    // One of the Hue-Lite cards inside, handed hass along with the rest.
    _card(config) {
      const card = document.createElement(config.type.replace(/^custom:/, ""));
      card.setConfig(config);
      if (this._hass) card.hass = this._hass;
      this._children.push(card);
      return card;
    }

    // Stop handing hass to a card that's gone (one of your own scenes, deleted).
    _forget(card) {
      this._children = this._children.filter((c) => c !== card);
    }

    get _layoutKey() {
      return this._config.layout_key || this.constructor.layoutKey;
    }

    async _load() {
      this._loaded = true;
      this._layout = await loadLayout(this._hass, this._layoutKey);
      this._layoutLoaded = true;
      this._arrange();
    }

    _save() {
      saveLayout(this._hass, this._layoutKey, this._layout);
    }

    _watching() {
      return [];
    }

    // A block: `head` above an empty body.
    _block(id, head) {
      const el = document.createElement("div");
      el.className = "block";
      el.dataset.id = id;
      const body = document.createElement("div");
      body.className = "body";
      el.append(head, body);
      this._blocks.set(id, el);
      return el;
    }

    _toggleCollapsed(id) {
      if (this._reordering) return;
      const c = this._layout.collapsed;
      this._layout.collapsed = c.includes(id) ? c.filter((x) => x !== id) : [...c, id];
      this._save();
      this._arrange();
    }

    // Whether a block is folded away (each starts open).
    _isCollapsed(id) {
      return this._layout.collapsed.includes(id);
    }

    // Applies the collapsed state, then redraws.
    _arrange() {
      for (const [id, el] of this._blocks) {
        const collapsed = this._isCollapsed(id);
        el.classList.toggle("collapsed", collapsed);
        this._showOpen(el, !collapsed);
      }
      this._update();
    }
  }

  // ---- Drag to reorder -----------------------------------------------------

  // How long a finger holds still before it picks up what's under it, so a
  // swipe still scrolls the page.
  const PICK_UP_MS = 250;

  const under = (el, x, y) => {
    const r = el.getBoundingClientRect();
    return x >= r.left && x < r.right && y >= r.top && y < r.bottom;
  };

  // Drag to reorder in `list`, by mouse, pen or finger: while `active()`, the
  // elements `items()` gives (in their order on the page) can be dragged
  // among themselves, taking each one's place as they pass over it, or moved
  // with the arrow keys when focused. Then `moved(ids)` gets their new order,
  // by `data-id`. Buttons inside them stay buttons. Call `sync()` on what it
  // returns whenever `active()` may have changed.
  function sortable(list, items, active, moved) {
    let drag = null;
    const ids = () => items().map((el) => el.dataset.id);
    // Keep the dragged item under the pointer, wherever the layout has put it.
    const follow = () => {
      const { el, grab, x, y } = drag;
      el.style.transform = "";
      const at = el.getBoundingClientRect();
      el.style.transform = `translate(${x - grab.x - at.left}px, ${y - grab.y - at.top}px)`;
    };
    const pickUp = () => {
      clearTimeout(drag.timer);
      drag.timer = null;
      drag.dragging = true;
      drag.el.classList.add("dragging");
      try { list.setPointerCapture(drag.pointer); } catch (err) { /* already up */ }
      follow();
    };
    const drop = (ev) => {
      if (!drag || ev.pointerId !== drag.pointer) return;
      const { el, timer, dragging } = drag;
      drag = null;
      clearTimeout(timer);
      el.classList.remove("dragging");
      el.style.transform = "";
      if (dragging) moved(ids());
    };
    list.addEventListener("pointerdown", (ev) => {
      const el = active() && ev.button === 0 && items().find((item) => item.contains(ev.target));
      const button = ev.target.closest("button");
      if (!el || (button && button !== el)) return;
      const at = el.getBoundingClientRect();
      drag = {
        el, pointer: ev.pointerId, x: ev.clientX, y: ev.clientY, from: [ev.clientX, ev.clientY],
        grab: { x: ev.clientX - at.left, y: ev.clientY - at.top }, dragging: false,
        timer: ev.pointerType === "touch" ? setTimeout(pickUp, PICK_UP_MS) : null,
      };
    });
    list.addEventListener("pointermove", (ev) => {
      if (!drag || ev.pointerId !== drag.pointer) return;
      drag.x = ev.clientX;
      drag.y = ev.clientY;
      if (!drag.dragging) {
        if (Math.hypot(drag.x - drag.from[0], drag.y - drag.from[1]) < 6) return;
        // A finger moving before it's picked anything up is scrolling.
        if (drag.timer) return drop(ev);
        pickUp();
      }
      const all = items();
      const over = all.find((item) => item !== drag.el && under(item, drag.x, drag.y));
      if (over) over[all.indexOf(over) > all.indexOf(drag.el) ? "after" : "before"](drag.el);
      follow();
    });
    list.addEventListener("pointerup", drop);
    list.addEventListener("pointercancel", drop);
    list.addEventListener("contextmenu", (ev) => { if (active()) ev.preventDefault(); });
    list.addEventListener("keydown", (ev) => {
      const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[ev.key];
      const all = items();
      const from = all.indexOf(ev.target);
      if (!active() || !step || from < 0) return;
      ev.preventDefault();
      const to = all[from + step];
      if (!to) return;
      to[step > 0 ? "after" : "before"](ev.target);
      moved(ids());
      ev.target.focus();
    });
    // Once something's picked up, the finger moves it instead of the page.
    // A touch listener that can do that makes the browser wait for the
    // page's script before every scroll that starts over it, so it's only
    // there while dragging's on.
    const hold = (ev) => { if (drag?.dragging) ev.preventDefault(); };
    let holding = false;
    return {
      sync() {
        if (active() === holding) return;
        holding = active();
        if (holding) list.addEventListener("touchmove", hold, { passive: false });
        else list.removeEventListener("touchmove", hold);
      },
    };
  }

  // How something being dragged looks, and what's draggable while it can be.
  const DRAG_CSS = `
    .dragging { position: relative; z-index: 2; cursor: grabbing; }
    .dragging > :not(button), button.dragging { scale: 1.03; box-shadow: 0 8px 24px rgba(0, 0, 0, 0.3); border-radius: 12px; }
    .draggable { cursor: grab; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
    .hint { font-size: 12px; line-height: 16px; color: var(--secondary-text-color); }`;

  // ---- Shared settings -----------------------------------------------------

  // What every dashboard shares, kept by Hue-Lite: each room's and light's
  // scenes (`layouts`, by key), each dimmer's settings (`dimmers`, by device
  // id), with a dimmer's scenes until they're set (`dimmer_default`), and
  // your own scenes (`custom`, by id, with the colours bulbs report for them).
  // One subscription per page tells every card that's watching (through its
  // `_sharedChanged`) whenever they change, from any dashboard.
  const shared = { data: null, cards: new Set(), connection: null, onReady: null, unsub: null, generation: 0, retry: null };
  // While Hue-Lite isn't running yet, ask again every this many seconds, this many times (three minutes).
  const SHARED_RETRY_S = 5;
  const SHARED_TRIES = 36;

  function watchShared(hass, card) {
    shared.cards.add(card);
    if (shared.data) card._sharedChanged();
    if (shared.connection === hass.connection) return;
    if (shared.connection && shared.onReady) shared.connection.removeEventListener?.("ready", shared.onReady);
    if (shared.unsub) { Promise.resolve().then(shared.unsub).catch(() => {}); shared.unsub = null; }
    shared.connection = hass.connection;
    shared.onReady = () => { shared.unsub = null; subscribeShared(hass.connection); };
    subscribeShared(hass.connection);
    // Back after Home Assistant restarted (or the phone lost its
    // connection): ask again, which also brings what changed meanwhile.
    hass.connection.addEventListener?.("ready", shared.onReady);
  }

  // Home Assistant lets a page back in while it's starting, before Hue-Lite
  // is, and never asks again for a subscription that was turned down then:
  // so this asks itself, and keeps asking for a while.
  function subscribeShared(connection, tries = 0) {
    clearTimeout(shared.retry);
    const generation = ++shared.generation;
    const current = () => generation === shared.generation;
    connection.subscribeMessage((data) => {
      if (!current()) return;
      shared.data = data;
      for (const c of shared.cards) c._sharedChanged();
    }, { type: `${DOMAIN}/subscribe` }, { resubscribe: false }).then(
      (unsubscribe) => {
        if (!current()) Promise.resolve().then(unsubscribe).catch(() => {});
        else shared.unsub = unsubscribe;
      },
      () => {
        if (current() && tries < SHARED_TRIES) {
          shared.retry = setTimeout(() => subscribeShared(connection, tries + 1), SHARED_RETRY_S * 1000);
        }
      },
    );
  }

  // Change a shared setting here straight away, then in Hue-Lite (which
  // tells every dashboard, this one included). If Hue-Lite turns it down
  // (only admins set dimmers, say), it's put back and a message says why.
  function changeShared(hass, { type, ...message }, apply) {
    // The settings this changes (replaced whenever Hue-Lite sends them), and a copy from before.
    const before = shared.data && { current: shared.data, data: structuredClone(shared.data) };
    const changed = () => { for (const c of shared.cards) c._sharedChanged(); };
    if (shared.data) {
      apply(shared.data);
      changed();
    }
    hass.callWS({ type: `${DOMAIN}/${type}`, ...message }).catch((err) => {
      // Put back as it was, unless Hue-Lite has sent the settings since
      // (which never had this change in them, and may have others').
      if (before && shared.data === before.current) {
        shared.data = before.data;
        changed();
      }
      toast(`Couldn't save that: ${err?.message || err?.code || err}`);
    });
  }

  // A message at the bottom of the screen, as Home Assistant shows its own.
  function toast(message) {
    document.querySelector("home-assistant")?.dispatchEvent(
      new CustomEvent("hass-notification", { detail: { message }, bubbles: true, composed: true }));
  }

  function setScenes(hass, key, scenes) {
    changeShared(hass, { type: "set_scenes", key, scenes }, (data) => {
      if (scenes) data.layouts[key] = scenes;
      else delete data.layouts[key];
    });
  }

  function setDimmer(hass, deviceId, changes) {
    changeShared(hass, { type: "set_dimmer", device_id: deviceId, ...changes }, (data) => {
      const settings = { ...data.dimmers[deviceId], ...changes };
      if (settings.quick_off === true) delete settings.quick_off;
      if (settings.button_4 === "other_rooms") delete settings.button_4;
      for (const key of Object.keys(settings)) if (settings[key] == null || settings[key].length === 0) delete settings[key];
      if (Object.keys(settings).length) data.dimmers[deviceId] = settings;
      else delete data.dimmers[deviceId];
    });
  }

  // ---- Scene sets ----------------------------------------------------------

  // A set's scenes as saved ({order, hidden}), completed: in the saved order
  // then any it hasn't seen yet in the default one, or `fallback` when
  // nothing's saved. Unseen ones are hidden when `hideUnseen` says so: by
  // default your own scenes (shown only where they were made), while a new
  // built-in one shows; a dimmer's cycle hides them all, as it doesn't
  // change by itself.
  function sceneOrder(all, saved, fallback, hideUnseen = isCustom) {
    const s = saved || fallback || { order: [], hidden: [] };
    const unseen = all.filter((id) => !s.order.includes(id));
    const order = [...s.order.filter((id) => all.includes(id)), ...unseen];
    const hidden = [...s.hidden.filter((id) => all.includes(id)), ...unseen.filter(hideUnseen)];
    if (!Array.isArray(s.more)) return { order, hidden };
    const more = [...s.more.filter((id) => order.includes(id)), ...(s.more.length ? unseen : [])];
    return {
      order: [...order.filter((id) => !more.includes(id)), ...more],
      hidden,
      more,
    };
  }

  const SCENES_CSS = `
    button { border: none; background: none; color: var(--secondary-text-color); font: inherit; font-size: 13px; cursor: pointer;
             display: inline-flex; align-items: center; gap: 4px; padding: 6px 8px; border-radius: 18px; --mdc-icon-size: 20px; }
    button:hover { background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.06); }
    button.active { color: var(--primary-color); background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.12); }
    .scenes { display: grid; grid-template-columns: repeat(12, 1fr); gap: 8px; }
    .cell { position: relative; grid-column: span 3; height: 88px; }
    .cell > hue-lite-scene-tile { display: block; height: 100%; }
    .scenes:not(.editing) > .cell.off { display: none; }
    .scenes.editing > .cell.off > hue-lite-scene-tile { opacity: 0.35; }
    :is(.eye, .pen) { display: none; position: absolute; top: 3px; left: 3px; width: 26px; height: 26px; padding: 0; justify-content: center;
           --mdc-icon-size: 16px; color: var(--primary-text-color); box-shadow: 0 1px 3px rgba(0, 0, 0, 0.3);
           background: var(--ha-card-background, var(--card-background-color, #fff)); }
    :is(.eye, .pen)::after { content: ""; position: absolute; inset: -8px; }
    :is(.eye, .pen):hover { background: var(--ha-card-background, var(--card-background-color, #fff)); }
    .pen { left: auto; right: 3px; }
    .step-badge { display: none; position: absolute; top: 4px; left: 4px; width: 20px; height: 20px; border-radius: 50%;
                  align-items: center; justify-content: center; font-size: 11px; font-weight: 600; pointer-events: none;
                  color: var(--primary-text-color); background: var(--ha-card-background, var(--card-background-color, #fff));
                  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.25); }
    .scenes.numbered:not(.editing) > .cell:not(.off):not(.gone) > .step-badge { display: inline-flex; }
    .scenes.editing > .cell > :is(.eye, .pen) { display: inline-flex; }
    .add { display: none; grid-column: span 3; height: 88px; box-sizing: border-box; flex-direction: column; justify-content: center;
           border: 2px dashed var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.12));
           border-radius: var(--ha-card-border-radius, 12px); --mdc-icon-size: 24px; }
    .scenes.editing > .add { display: inline-flex; }
    .scenes > .cell.gone, .expander[hidden] { display: none; }
    .scenes:not(.editing):not(.expanded) > .cell.beyond { display: none; }
    .scenes.editing > .cell.beyond > hue-lite-scene-tile {
      outline: 1.5px dashed var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.28));
      outline-offset: -1.5px; border-radius: var(--ha-card-border-radius, 12px); }
    .expander { grid-column: span 3; height: 88px; box-sizing: border-box; flex-direction: column; justify-content: center; gap: 0;
                border-radius: var(--ha-card-border-radius, 12px); --mdc-icon-size: 22px; color: var(--secondary-text-color);
                background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.06); }
    .expander:hover { background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.1); }
    .expander .what { font-weight: 500; color: var(--primary-text-color); }
    .expander small { font-size: 11px; line-height: 14px; }
    .scenes.expanded > .expander { background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.14); color: var(--primary-color); }
    .scenes.expanded > .expander .what { color: var(--primary-color); }
    .scenes.editing > .expander { border: 2px dashed var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.12)); }
    .edit-row { grid-column: span 12; display: flex; align-items: center; justify-content: flex-end; gap: 4px; }
    .edit-row .hint { flex: 1; padding-left: 4px; }
    .scenes:not(.editing) > .edit-row :is(.hint, .reset), .edit-row[hidden] { display: none; }`;

  // A set of scene tiles (four to a row), with a row under them: while it's
  // being edited the tiles drag into another order, their eye shows or hides
  // them, and Reset puts the built-in ones back as `usual()` has them
  // ({order, hidden}; by default all, in the order they came), leaving your
  // own as they were.
  // `holder` makes the tile cards (`_card`, so it hands them hass) and
  // forgets ones that go (`_forget`). `configs` are the built-in scenes'
  // tiles; your own scenes join them (`sync`) with the same lights and target.
  // `save(scenes)` keeps a new {order, hidden}, or null for the default;
  // `edit()`, if given, starts or stops editing from an Edit scenes button;
  // `editor(config)`, if given, opens the scene editor while editing: from a
  // tile's pencil (its config: one of your own to change, or a built-in one
  // to copy), or from the + tile at the end (null: a new one).
  // With `more`, by default it shows two rows at most: past that, the last
  // place is a More tile that opens (and closes) the rest. Dragging scenes in
  // front of More or behind it (or dragging More) adjusts how many show
  // before More. Built-in colour scenes aren't drawn while `noColour` (none
  // of its lights can show colour).
  class SceneSet {
    constructor(holder, configs, { save, edit, editor, hint, resetTitle, usual, more, keepOne, numbered }) {
      this.holder = holder;
      this.save = save;
      // For a dimmer's scenes (On needs one): the message shown instead of
      // hiding the last scene that's shown.
      this.keepOne = keepOne;
      this.editor = editor;
      this.editing = false;
      this.more = Boolean(more);
      this.numbered = Boolean(numbered);
      this.expanded = false;
      this.noColour = false;
      this.grid = document.createElement("div");
      this.grid.className = `scenes ${this.numbered ? "numbered" : ""}`;
      const { preset, light, ...base } = configs.find((c) => c.preset) || {};
      this.base = base;
      // The lights its scenes are for.
      this.lights = base.entities || [];
      this.custom = null;
      this.tiles = [];
      this.grid.innerHTML = `${editor
        ? `<button class="add" title="Make a scene of your own"><ha-icon icon="mdi:plus"></ha-icon><span>New scene</span></button>` : ""}
        <button class="expander" hidden><ha-icon></ha-icon><span class="what"></span><small></small></button>`;
      if (editor) onActivate(this.grid.querySelector(".add"), () => editor(null));
      onActivate(this.grid.querySelector(".expander"), () => {
        if (this.editing) return;
        this.expanded = !this.expanded;
        this.arrange(this.scenes, this.editing);
      });
      this.grid.insertAdjacentHTML("beforeend", `
        <div class="edit-row">
          <span class="hint"></span>
          <button class="reset"><ha-icon icon="mdi:restore"></ha-icon><span>Reset</span></button>
          ${edit ? `<button class="edit" title="Put the scenes in another order or hide some"><ha-icon></ha-icon><span></span></button>` : ""}
        </div>`);
      this.grid.querySelector(".hint").textContent = hint
        || "Drag the scenes into the order you want (those after More are behind it); the eye shows or hides one, the pencil changes or copies one.";
      const reset = this.grid.querySelector(".reset");
      reset.title = resetTitle || "Back to the usual order, with every built-in scene shown; your own stay as they are";
      onActivate(reset, () => {
        const mine = this.scenes.order.filter((id) => isCustom(id) && !this.scenes.hidden.includes(id));
        const back = usual ? usual() : { order: builtIn, hidden: [] };
        save(mine.length ? { order: [...back.order, ...mine], hidden: back.hidden } : null);
      });
      if (edit) onActivate(this.grid.querySelector(".edit"), edit);
      for (const config of configs) this._add(config);
      const builtIn = this.ids;
      this.scenes = sceneOrder(this.ids);
      this.sorter = sortable(
        this.grid,
        () => [...this.grid.querySelectorAll(":scope > :is(.cell:not(.gone), .expander:not([hidden]))")],
        () => this.editing,
        () => save(this._fromDom()),
      );
    }

    // The scenes in their order on the page, with those after More in `more`.
    _fromDom() {
      const order = [];
      const more = [];
      let behind = false;
      for (const el of this.grid.querySelectorAll(":scope > :is(.cell, .expander)")) {
        if (el.classList.contains("expander")) behind = true;
        else {
          order.push(el.dataset.id);
          if (behind) more.push(el.dataset.id);
        }
      }
      return this.more ? { order, hidden: this.scenes.hidden, more } : { order, hidden: this.scenes.hidden };
    }

    get ids() {
      return this.tiles.map((t) => t.id);
    }

    // Where tiles go: before the + tile, or the row under them.
    get _end() {
      return this.grid.querySelector(":scope > .add") || this.grid.querySelector(".edit-row");
    }

    // A tile, with its eye (and pencil, in a set with the editor; Natural
    // light has none, as it isn't made of colours).
    _add(config) {
      const cell = document.createElement("div");
      const card = this.holder._card(config);
      const tile = { id: card.scene.id, cell, card, config };
      cell.className = "cell";
      cell.dataset.id = tile.id;
      cell.innerHTML = `<button class="eye"><ha-icon></ha-icon></button>${this.numbered ? `<span class="step-badge"></span>` : ""}${this.editor && !config.natural
        ? `<button class="pen"><ha-icon icon="mdi:pencil-outline"></ha-icon></button>` : ""}`;
      cell.prepend(card);
      const eye = cell.querySelector(".eye");
      onActivate(eye, () => {
        const { order, hidden } = this.scenes;
        const shown = order.filter((id) => !hidden.includes(id) && !(this.noColour && COLOUR_SCENE_IDS.has(id)));
        if (this.keepOne && shown.length === 1 && shown[0] === tile.id) {
          toast(this.keepOne);
          return;
        }
        const nextHidden = hidden.includes(tile.id) ? hidden.filter((s) => s !== tile.id) : [...hidden, tile.id];
        this.save({ order, hidden: nextHidden, ...(this.scenes.more ? { more: this.scenes.more } : {}) });
        eye.focus();
      });
      const pen = cell.querySelector(".pen");
      if (pen) onActivate(pen, () => this.editor(tile.config));
      this._end.before(cell);
      this.tiles.push(tile);
    }

    // Your own scenes as they are now (by id, from the shared settings): a
    // new one gets a tile, a changed one's is redrawn, a deleted one's goes.
    sync(custom = {}) {
      // Hue-Lite sends them afresh with every change to the shared settings.
      if (custom === this.custom) return;
      this.custom = custom;
      for (const tile of this.tiles.filter((t) => isCustom(t.id) && !custom[t.id])) {
        tile.cell.remove();
        this.holder._forget(tile.card);
      }
      this.tiles = this.tiles.filter((t) => !isCustom(t.id) || custom[t.id]);
      for (const [id, scene] of Object.entries(custom)) {
        const config = { ...this.base, preset: id, name: scene.name, icon: scene.icon, light: { rgb_colors: scene.rgb_colors } };
        const tile = this.tiles.find((t) => t.id === id);
        if (!tile) this._add(config);
        else if (JSON.stringify(config) !== JSON.stringify(tile.config)) {
          tile.config = config;
          tile.card.setConfig(config);
        }
      }
    }

    // Shows `scenes` (completed, as sceneOrder makes them), editing or not.
    // Tiles are only moved when they're out of order, so what has the
    // keyboard's focus keeps it.
    arrange(scenes, editing) {
      this.scenes = scenes;
      this.editing = editing;
      const cells = new Map(this.tiles.map((t) => [t.id, t.cell]));
      const row = this.grid.querySelector(".edit-row");
      const end = this._end;
      const shown = [...this.grid.querySelectorAll(":scope > .cell")].map((c) => c.dataset.id);
      if (shown.join() !== scenes.order.join()) for (const id of scenes.order) end.before(cells.get(id));
      let step = 0;
      for (const id of scenes.order) {
        const tile = this.tiles.find((t) => t.id === id);
        if (!tile) continue;
        const { cell, card } = tile;
        const off = scenes.hidden.includes(id);
        const gone = this.noColour && COLOUR_SCENE_IDS.has(id);
        cell.classList.toggle("off", off);
        cell.classList.toggle("draggable", editing);
        // While editing, the cell takes the taps and the keyboard, not the tile.
        card.inert = editing;
        if (editing) cell.tabIndex = 0;
        else cell.removeAttribute("tabindex");
        const badge = cell.querySelector(".step-badge");
        if (badge) badge.textContent = !off && !gone ? String(++step) : "";
        const eye = cell.querySelector(".eye");
        eye.title = `${off ? "Show" : "Hide"} ${card.scene.name}`;
        eye.setAttribute("aria-label", `Show ${card.scene.name}`);
        eye.setAttribute("aria-pressed", String(!off));
        eye.querySelector("ha-icon").setAttribute("icon", off ? "mdi:eye-off-outline" : "mdi:eye-outline");
        const pen = cell.querySelector(".pen");
        if (pen) pen.title = isCustom(id) ? `Change ${card.scene.name}` : `Make a scene from ${card.scene.name}`;
      }
      this._placeMore(scenes, cells);
      this.grid.classList.toggle("editing", editing);
      const edit = this.grid.querySelector(".edit");
      // With nothing in it (a set that can't be edited, not being edited), no row.
      row.hidden = (!edit || edit.hidden) && !editing;
      if (edit) {
        edit.classList.toggle("active", editing);
        edit.querySelector("span").textContent = editing ? "Done" : "Edit scenes";
        edit.querySelector("ha-icon").setAttribute("icon", editing ? "mdi:check" : "mdi:pencil-outline");
      }
      this.sorter.sync();
    }

    // Whether any of its lights can show colour (one that hasn't said counts
    // as if it can); when none can, the built-in colour scenes go.
    colour(can) {
      if (this.noColour === !can) return;
      this.noColour = !can;
      this.arrange(this.scenes, this.editing);
    }

    // Leaves out colour scenes no light can show, and puts More before the
    // scenes behind it (`scenes.more`, or by default after the seventh scene
    // shown when there are more than two rows of them): the scenes after it
    // are behind it until it's opened (while editing, they're all shown,
    // with More between them).
    _placeMore(scenes, cells) {
      const gone = (id) => this.noColour && COLOUR_SCENE_IDS.has(id);
      const shown = scenes.order.filter((id) => !scenes.hidden.includes(id) && !gone(id));
      let last = Infinity;
      if (this.more) {
        if (Array.isArray(scenes.more)) {
          last = scenes.order.length - scenes.more.length - 1;
        } else {
          const cut = shown.length > 2 * PER_ROW ? shown[2 * PER_ROW - 2] : shown.at(-1);
          last = cut ? scenes.order.indexOf(cut) : scenes.order.length - 1;
        }
      }
      let behind = 0;
      scenes.order.forEach((id, i) => {
        const isGone = gone(id);
        const isBeyond = i > last;
        cells.get(id).classList.toggle("gone", isGone);
        cells.get(id).classList.toggle("beyond", isBeyond);
        if (isBeyond && !isGone && !scenes.hidden.includes(id)) behind++;
      });
      const more = this.grid.querySelector(".expander");
      const showMore = this.more && (this.editing || behind > 0);
      more.hidden = !showMore;
      this.grid.classList.toggle("expanded", behind > 0 && this.expanded && !this.editing);
      if (!showMore) return;
      const before = last >= 0 ? cells.get(scenes.order[last]) : null;
      if (before ? before.nextElementSibling !== more : this.grid.firstElementChild !== more) {
        if (before) before.after(more);
        else this.grid.prepend(more);
      }
      const open = this.expanded && !this.editing;
      more.classList.toggle("draggable", this.editing);
      more.setAttribute("aria-expanded", String(open));
      more.querySelector("ha-icon").setAttribute("icon", open ? "mdi:chevron-up" : "mdi:chevron-down");
      more.querySelector(".what").textContent = open ? "Less" : "More";
      more.querySelector("small").textContent = this.editing ? "the rest go here" : open ? "" : `${behind} more`;
      more.title = this.editing ? "Scenes after More are behind it: drag one in front to show it straight away"
        : open ? "Show fewer scenes" : "Show the rest of the scenes";
    }
  }

  // ---- Rooms card ----------------------------------------------------------

  // Each block (a room with one light, each light of a room with several, a
  // label group) headed by a light bar for its lights (`head`): its icon
  // switches them on or off, the slider dims them, Auto puts them on Auto,
  // and tapping the rest of it shows or hides its scenes (`scenes`). Reorder
  // shows just the bars, to drag into another order; new blocks join after
  // the one before them. With `toolbar: false` there's no Rooms heading,
  // Collapse all or Reorder (the Whole home block uses that, with a
  // `layout_key` of its own). Like Hue, each has its own scenes: Edit scenes
  // under them lets you drag the tiles into another order and hide some
  // with their eye.
  class HueLiteRooms extends CollapsibleBlocks {
    static layoutKey = "hue_lite_rooms";

    _validate(config) {
      if (!Array.isArray(config.rooms)) throw new Error("rooms is required");
      this._reordering = false;
      this._editing = null;
    }

    getCardSize() {
      return 10;
    }

    // The saved order, with any blocks it doesn't know yet (a new room or
    // light) after the block before them in the usual order.
    _orderedIds() {
      const usual = this._config.rooms.map((r) => r.id);
      const order = this._layout.order.filter((id) => usual.includes(id));
      usual.forEach((id, i) => {
        if (!order.includes(id)) order.splice(i ? order.indexOf(usual[i - 1]) + 1 : 0, 0, id);
      });
      return order;
    }

    _render() {
      this._root.innerHTML = `
        <style>
          ${BLOCKS_CSS}
          ${DRAG_CSS}
          .toolbar { display: flex; align-items: center; gap: 4px; padding: 0 4px 8px; }
          .toolbar h2 { flex: 1; }
          .toolbar .hint { display: none; flex: 1; }
          .reordering .toolbar :is(h2, .hint) { display: block; flex: none; }
          .reordering .toolbar .hint { flex: 1; padding-left: 8px; }
          .reordering .fold { display: none; }
          ${SCENES_CSS}
          .head > hue-lite-light-bar { display: block; }
          .sub-lights { display: flex; flex-direction: column; gap: 6px; padding: 6px; border-radius: 12px;
                        background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.03); }
          .reordering .block .head { outline: 1.5px dashed var(--primary-color); outline-offset: -1.5px; border-radius: var(--ha-card-border-radius, 12px); }
          .reordering .body { display: none; }
        </style>
        <div class="rooms">
        ${this._config.toolbar === false ? "" : `
        <div class="toolbar">
          <h2>Rooms</h2>
          <span class="hint">Drag the rooms into the order you want</span>
          <button class="fold" title="Collapse or expand every room"><ha-icon icon="mdi:unfold-less-horizontal"></ha-icon><span>Collapse all</span></button>
          <button class="reorder" title="Drag the rooms into another order"><ha-icon icon="mdi:swap-vertical"></ha-icon><span>Reorder</span></button>
        </div>`}
        <div class="blocks"></div>
        </div>`;

      const list = this._root.querySelector(".blocks");
      this._sorter = sortable(list, () => [...list.children], () => this._reordering, (ids) => {
        this._layout.order = ids;
        this._save();
        this._arrange();
      });
      // Each block's scene tiles, with their own Edit scenes, by its id. A
      // home with many lights has hundreds, so each block's are only made
      // the first time it's open (`_unbuilt` until then).
      this._sets = new Map();
      this._unbuilt = new Map();
      for (const r of this._config.rooms) {
        const head = document.createElement("div");
        head.className = "head";
        const bar = this._card(r.head);
        bar.addEventListener("hue-lite-expand", () => this._toggleCollapsed(r.id));
        head.appendChild(bar);
        const el = this._block(r.id, head);
        list.appendChild(el);
        if (r.sub?.length || r.scenes?.length) {
          this._unbuilt.set(r.id, () => {
            const body = el.querySelector(".body");
            if (r.sub?.length) {
              const drawer = document.createElement("div");
              drawer.className = "sub-lights";
              for (const sub of r.sub) drawer.appendChild(this._card(sub));
              body.appendChild(drawer);
            }
            if (r.scenes?.length) this._sceneSet(r.id, r.scenes, body, r.show);
          });
        }
      }

      if (this._config.toolbar === false) return;
      onActivate(this._root.querySelector(".fold"), () => {
        const ids = this._config.rooms.map((r) => r.id);
        const allCollapsed = ids.every((id) => this._isCollapsed(id));
        this._layout.collapsed = allCollapsed ? [] : ids;
        this._save();
        this._arrange();
      });
      onActivate(this._root.querySelector(".reorder"), () => {
        this._reordering = !this._reordering;
        if (this._reordering) this._editing = null;
        this._arrange();
      });
    }

    // A block's scene tiles (shared by everyone under its id), added to
    // `container`. A scene made from them is shown where `show` says.
    _sceneSet(key, configs, container, show = { layouts: [key], dimmers: [] }) {
      const set = new SceneSet(this, configs, {
        save: (scenes) => setScenes(this._hass, key, scenes),
        edit: () => {
          this._editing = this._editing === key ? null : key;
          this._arrange();
        },
        editor: (config) => openSceneEditor(this._hass, config, show, configs[0]?.entities),
        more: true,
      });
      set.key = key;
      container.appendChild(set.grid);
      this._sets.set(key, set);
    }

    // Every light in its blocks: a bulb that comes back, or reports what
    // it can do, can change whether a block's colour scenes show.
    _watching() {
      return [...new Set(this._config.rooms.flatMap((r) => [...(r.head?.entities || []), ...(r.scenes?.[0]?.entities || [])]))];
    }

    _update() {
      for (const set of this._sets.values()) set.colour(mayShowColour(this._hass, set.lights));
    }

    _sharedChanged() {
      this._arrange();
    }

    _showOpen(el, open) {
      el.querySelector(".head > hue-lite-light-bar").expanded = open;
    }

    // Puts the rooms in order and their scenes in each room's order (hidden
    // ones left out, or dimmed while editing), and applies the collapsed,
    // reorder and editing states. Rooms are only moved when they're out of
    // order, so what has the keyboard's focus keeps it.
    _arrange() {
      const list = this._root.querySelector(".blocks");
      const order = this._orderedIds();
      const ids = (els) => els.map((x) => x.dataset.id).join();
      if (ids([...list.children]) !== order.join()) for (const id of order) list.appendChild(this._blocks.get(id));
      // While dragging's on, what's being dragged takes the taps and the
      // keyboard's focus, not the bars and tiles in it.
      for (const el of list.children) {
        el.classList.toggle("draggable", this._reordering);
        el.querySelector(".head").inert = this._reordering;
        if (this._reordering) el.tabIndex = 0;
        else el.removeAttribute("tabindex");
      }
      this._sorter.sync();
      // Once it's known which blocks this person has folded away, the open
      // ones get their tiles.
      if (this._layoutLoaded) {
        for (const [id, build] of this._unbuilt) {
          if (!this._isCollapsed(id)) {
            this._unbuilt.delete(id);
            build();
          }
        }
      }
      for (const set of this._sets.values()) {
        set.sync(shared.data?.custom);
        set.arrange(sceneOrder(set.ids, shared.data?.layouts[set.key]), this._editing === set.key);
      }
      this._root.querySelector(".rooms").classList.toggle("reordering", this._reordering);
      const reorder = this._root.querySelector(".reorder");
      const fold = this._root.querySelector(".fold");
      if (reorder && fold) {
        reorder.classList.toggle("active", this._reordering);
        reorder.querySelector("span").textContent = this._reordering ? "Done" : "Reorder";
        const allCollapsed = order.every((id) => this._isCollapsed(id));
        fold.querySelector("span").textContent = allCollapsed ? "Expand all" : "Collapse all";
        fold.querySelector("ha-icon").setAttribute("icon", allCollapsed ? "mdi:unfold-more-horizontal" : "mdi:unfold-less-horizontal");
      }
      super._arrange();
    }
  }

  // ---- Routines card -------------------------------------------------------

  // Wake up, Evening, Coming & Going and Away as blocks holding Home Assistant's own
  // cards (entities, tile, heading). The summary goes on its own line under
  // the title, so it isn't cut off on a phone. Tapping the "Routines"
  // heading folds the whole card away. `footer` cards (the Timings & fades
  // link) come after the blocks.
  //   {routines: [{id, name, icon, cards}], footer, entities}
  // `entities` are Hue-Lite's entity ids, for the summaries.
  const isOn = (hass, id) => hass.states[id]?.state === "on";
  const clock = (hass, id) => (hass.states[id]?.state || "").slice(0, 5);
  const SUMMARIES = {
    wake_up: (hass, e) => {
      const days = (toggle, time, label) => `${label} ${isOn(hass, toggle) ? clock(hass, time) : "off"}`;
      return `${days(e.wake_up_weekdays, e.wake_up_weekday, "Mon–Fri")} · ${days(e.wake_up_weekends, e.wake_up_weekend, "Sat & Sun")}`;
    },
    evening: (hass, e) => {
      const nights = (toggle, time, label) => `${label} ${isOn(hass, toggle) ? `till ${clock(hass, time)}` : "off"}`;
      return `${nights(e.evening_weeknights, e.bedtime_weeknight, "Sun–Thu")} · ${nights(e.evening_weekends, e.bedtime_weekend, "Fri & Sat")}`;
    },
    coming_going: (hass, e) => {
      const arrive = !isOn(hass, e.coming_home_enabled) ? "nothing" : isOn(hass, e.coming_home_only_dark) ? "lights on after dark" : "lights on";
      return `Coming: ${arrive} · Going: ${isOn(hass, e.leaving_home_enabled) ? "lights off" : "nothing"}`;
    },
    away: (hass, e) => (isOn(hass, e.mimic_presence) ? "Mimicking presence in the evening" : "Off"),
  };
  // Home Assistant's own cards come from its card helpers, loaded once.
  let cardHelpers;
  const loadCardHelpers = () => (cardHelpers = cardHelpers || window.loadCardHelpers());
  // The whole card's folded state, kept with the blocks' under this id.
  const ALL_ROUTINES = "all";

  const PHASE_NAMES = { day: "Before start", evening: "Evening", wind_down: "Wind down", nightlight: "Nightlight", night: "Off" };
  const ROUTINE_ROLES = { wake_up: ["wake_up"], evening: ["evening"], coming_going: ["coming_home", "first_home"], away: ["evening"] };
  const toMin = (hhmm) => { const [h, m] = (hhmm || "0:0").split(":").map(Number); return (h || 0) * 60 + (m || 0); };
  const fmtMin = (m) => `${String(Math.floor(((m % 1440) + 1440) % 1440 / 60)).padStart(2, "0")}:${String(((m % 60) + 60) % 60).padStart(2, "0")}`;

  // Its blocks come from `_blocksConfig()` ({id, name, icon}), filled by
  // `_fillBody` and summed up by `_summary`; the Dimmers card is one too.
  class HueLiteRoutines extends CollapsibleBlocks {
    static layoutKey = "hue_lite_routines";
    static title = "Routines";

    _validate(config) {
      if (!Array.isArray(config.routines)) throw new Error("routines is required");
    }

    _blocksConfig() {
      return this._config.routines;
    }

    _fillBody(render, body, r) {
      if (r.id === "evening") {
        const card = document.createElement("ha-card");
        card.className = "horizon";
        card.innerHTML = `
          <div class="h-top"><span class="h-dot"></span><strong class="h-status"></strong><span class="h-sub"></span></div>
          <svg viewBox="0 0 600 92" width="100%" height="92" style="display:block;cursor:ew-resize;touch-action:pan-y">
            <defs><linearGradient id="hl-ev-grad" x1="0" y1="0" x2="1" y2="0">
              <stop offset="0%" stop-color="#ffcea6" stop-opacity="0.25"/>
              <stop offset="20%" stop-color="#ffcea6" stop-opacity="0.7"/>
              <stop offset="70%" stop-color="#ff942b" stop-opacity="0.55"/>
              <stop offset="92%" stop-color="#ff4716" stop-opacity="0.35"/>
              <stop offset="100%" stop-color="#ff4716" stop-opacity="0.06"/>
            </linearGradient></defs>
            <path class="h-area" fill="url(#hl-ev-grad)"></path>
            <path class="h-line" fill="none" stroke="#ff942b" stroke-width="2.2"></path>
            <line class="h-cursor" y1="6" y2="70" stroke="currentColor" stroke-dasharray="3 3" opacity="0.55"></line>
            <circle class="h-pin" r="5" fill="#ff942b" stroke="#fff" stroke-width="1.8"></circle>
            <g class="h-ticks" font-size="10" fill="currentColor" opacity="0.65" text-anchor="middle"></g>
          </svg>`;
        body.appendChild(card);
        const svg = card.querySelector("svg");
        const scrubAt = (ev) => {
          if (!this._horizonPts) return;
          const rct = svg.getBoundingClientRect();
          if (!rct.width) return;
          this._scrubHorizon(card, Math.max(0, Math.min(1, (ev.clientX - rct.left) / rct.width)));
        };
        const endScrub = () => {
          if (!this._scrubbing) return;
          this._scrubbing = false;
          this._updateHorizon(card);
        };
        svg.addEventListener("pointerdown", (ev) => {
          this._scrubbing = true;
          try { svg.setPointerCapture(ev.pointerId); } catch (err) { /* ignore */ }
          scrubAt(ev);
        });
        svg.addEventListener("pointermove", (ev) => {
          if (this._scrubbing || ev.pointerType === "mouse") {
            this._scrubbing = true;
            scrubAt(ev);
          }
        });
        for (const type of ["pointerup", "pointercancel", "pointerleave"]) svg.addEventListener(type, endScrub);
      }
      if (this._config.roles && ROUTINE_ROLES[r.id]) {
        const chips = document.createElement("div");
        chips.className = "role-lights";
        body.appendChild(chips);
      }
      this._fill(render, body, r.cards);
    }

    _summary(id) {
      return SUMMARIES[id]?.(this._hass, this._config.entities || {}) || "";
    }

    _css() {
      return `
        .horizon { padding: 12px; }
        .h-top { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; font-size: 13px; flex-wrap: wrap; }
        .h-dot { width: 10px; height: 10px; border-radius: 50%; flex: none; background: #ff942b; }
        .h-sub { margin-left: auto; font-size: 12px; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
        .role-lights { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 2px 2px 4px; font-size: 12px; color: var(--secondary-text-color); }
        .role-chip { border: 1px solid var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.14)); border-radius: 16px;
                     background: var(--ha-card-background, var(--card-background-color, #fff)); color: var(--primary-text-color);
                     font: inherit; font-size: 12px; padding: 3px 10px; cursor: pointer; }
        .role-chip:hover { border-color: var(--primary-color); color: var(--primary-color); }`;
    }

    _watching() {
      return Object.values(this._config.entities || {}).filter(Boolean);
    }

    set hass(hass) {
      const regChanged = !this._regRef
        || hass.entities !== this._regRef[0]
        || hass.devices !== this._regRef[1]
        || hass.areas !== this._regRef[2];
      this._regRef = [hass.entities, hass.devices, hass.areas];
      super.hass = hass;
      if (regChanged && this._blocks) this._registryChanged();
    }

    _registryChanged() {
      for (const [id, el] of this._blocks) this._updateRoleLights(id, el);
    }

    getCardSize() {
      return 6;
    }

    _render() {
      this._scrubbing = false;
      this._root.innerHTML = `
        <style>
          ${BLOCKS_CSS}
          .card-head { display: inline-flex; align-items: center; gap: 2px; min-height: 32px; padding: 0 4px; margin-bottom: 8px;
                       cursor: pointer; user-select: none; -webkit-tap-highlight-color: transparent; border-radius: 8px; }
          .card-head .chev { --mdc-icon-size: 20px; }
          .folded .card-head .chev { transform: rotate(-90deg); }
          .folded :is(.blocks, .footer) { display: none; }
          .footer:not(:empty) { margin-top: 8px; }
          .head { display: flex; align-items: center; gap: 8px; min-height: 40px; padding: 0 4px; cursor: pointer; user-select: none;
                  color: var(--primary-text-color); -webkit-tap-highlight-color: transparent; border-radius: 8px; }
          .block-icon { --mdc-icon-size: 20px; color: var(--secondary-text-color); flex: none; }
          .text { flex: 1; min-width: 0; display: flex; flex-direction: column; padding: 4px 0; }
          .title { font-size: 16px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
          .summary { font-size: 13px; color: var(--secondary-text-color); }
          ${this._css()}
        </style>
        <div class="card">
          <div class="card-head" role="button" tabindex="0">
            <h2></h2><ha-icon class="chev" icon="mdi:chevron-down"></ha-icon>
          </div>
          <div class="blocks"></div>
          <div class="footer"></div>
        </div>`;
      const title = this.constructor.title;
      this._root.querySelector("h2").textContent = title;
      this._root.querySelector(".card-head").title = `Show or hide the ${title.toLowerCase()}`;
      onActivate(this._root.querySelector(".card-head"), () => this._toggleCollapsed(ALL_ROUTINES));
      const list = this._root.querySelector(".blocks");
      const render = (this._rendering = {});
      for (const r of this._blocksConfig()) {
        const el = this._block(r.id, this._heading(r));
        this._fillBody(render, el.querySelector(".body"), r);
        list.appendChild(el);
      }
      this._fill(render, this._root.querySelector(".footer"), this._config.footer || []);
    }

    // A routine's heading: chevron, icon, title and summary; tapping it opens
    // or closes the block.
    _heading(r) {
      const head = document.createElement("div");
      head.className = "head";
      head.setAttribute("role", "button");
      head.tabIndex = 0;
      head.innerHTML = `
        <ha-icon class="chev" icon="mdi:chevron-down"></ha-icon>
        <ha-icon class="block-icon"></ha-icon>
        <span class="text"><span class="title"></span><span class="summary"></span></span>`;
      head.querySelector(".title").textContent = r.name;
      head.querySelector(".block-icon").setAttribute("icon", r.icon);
      onActivate(head, () => this._toggleCollapsed(r.id));
      return head;
    }

    _showOpen(el, open) {
      el.querySelector(".head").setAttribute("aria-expanded", String(open));
    }

    // Folds the whole card or not, then the blocks.
    _arrange() {
      const folded = this._layout.collapsed.includes(ALL_ROUTINES);
      this._root.querySelector(".card").classList.toggle("folded", folded);
      this._root.querySelector(".card-head").setAttribute("aria-expanded", String(!folded));
      super._arrange();
    }

    // Fills a block once the card helpers have loaded, unless the card has
    // been rendered again in the meantime.
    async _fill(render, body, cards) {
      const helpers = await loadCardHelpers();
      if (render !== this._rendering) return;
      const before = body.querySelector(".role-lights");
      for (const config of cards) {
        const card = helpers.createCardElement(config);
        if (this._hass) card.hass = this._hass;
        body.insertBefore(card, before);
        this._children.push(card);
      }
    }

    _eveningGeometry() {
      const e = this._config.entities || {};
      const st = this._hass.states[e.evening_routine];
      const start = toMin(st?.attributes?.start || "16:30");
      let bed = toMin(st?.attributes?.bedtime || "23:00");
      if (bed <= start) bed += 1440;
      const num = (id, fallback) => {
        const raw = this._hass.states[id]?.state;
        const v = raw != null && raw !== "" ? Number(raw) : NaN;
        return Number.isFinite(v) ? v : fallback;
      };
      const brighten = num(e.evening_brighten_minutes, 60);
      const wind = num(e.evening_wind_down_minutes, 120);
      const nl = num(e.evening_nightlight_minutes, 30);
      const fade = num(e.bedtime_fade_minutes, 15);
      const t0 = start - 15;
      const tEnd = bed + fade;
      const span = Math.max(tEnd - t0, 60);
      const xOf = (m) => 12 + ((m - t0) / span) * 576;
      const yOf = (pct) => 70 - (pct / 100) * 58;
      const nlAt = Math.max(start, bed - nl);
      const brightEnd = Math.min(start + brighten, nlAt);
      const windStart = Math.min(nlAt, Math.max(brightEnd, bed - wind));
      const pts = [
        [t0, 0, "Before start"], [start, 5, "Start"], [brightEnd, 100, "Bright"],
        [windStart, 100, "Wind down"], [nlAt, 35, "Nightlight"], [bed, 35, "Bedtime"], [tEnd, 0, "Off"],
      ];
      return { t0, span, start, windStart, nlAt, bed, tEnd, xOf, yOf, pts, st };
    }

    _horizonY(pts, m) {
      for (let i = 1; i < pts.length; i++) {
        if (m <= pts[i][0]) {
          const [tA, pA] = pts[i - 1], [tB, pB] = pts[i];
          const f = tB === tA ? 1 : (m - tA) / (tB - tA);
          return pA + (pB - pA) * Math.max(0, Math.min(1, f));
        }
      }
      return 0;
    }

    _scrubHorizon(card, frac) {
      const g = this._horizonPts;
      const m = g.t0 + frac * g.span;
      const pct = Math.round(this._horizonY(g.pts, m));
      const x = g.xOf(m), y = g.yOf(pct);
      const phase = m < g.start ? "Before start" : m < g.windStart ? "Evening" : m < g.nlAt ? "Wind down" : m < g.bed ? "Nightlight" : "Bedtime fade";
      card.querySelector(".h-status").textContent = `${fmtMin(Math.round(m))} · ${phase}`;
      card.querySelector(".h-sub").textContent = `${pct}% brightness`;
      card.querySelector(".h-cursor").setAttribute("x1", x);
      card.querySelector(".h-cursor").setAttribute("x2", x);
      card.querySelector(".h-pin").setAttribute("cx", x);
      card.querySelector(".h-pin").setAttribute("cy", y);
    }

    _updateHorizon(card) {
      const g = (this._horizonPts = this._eveningGeometry());
      if (this._scrubbing) return;
      const d = g.pts.map(([m, pct], i) => `${i ? "L" : "M"} ${g.xOf(m).toFixed(1)} ${g.yOf(pct).toFixed(1)}`).join(" ");
      card.querySelector(".h-line").setAttribute("d", d);
      card.querySelector(".h-area").setAttribute("d", `${d} L ${g.xOf(g.tEnd).toFixed(1)} 70 L ${g.xOf(g.t0).toFixed(1)} 70 Z`);
      const now = new Date();
      let nowM = now.getHours() * 60 + now.getMinutes();
      if (nowM < g.t0 - 180) nowM += 1440;
      const clampedM = Math.max(g.t0, Math.min(g.tEnd, nowM));
      const off = g.st?.state === "day" || g.st?.state === "night";
      const pct = off ? 0 : Math.round(g.st?.attributes?.brightness_pct ?? this._horizonY(g.pts, clampedM));
      const x = g.xOf(clampedM), y = g.yOf(pct);
      const rgb = g.st?.attributes?.rgb_color || [255, 148, 43];
      card.querySelector(".h-dot").style.background = `rgb(${rgb})`;
      card.querySelector(".h-pin").setAttribute("fill", `rgb(${rgb})`);
      card.querySelector(".h-pin").setAttribute("cx", x);
      card.querySelector(".h-pin").setAttribute("cy", y);
      card.querySelector(".h-cursor").setAttribute("x1", x);
      card.querySelector(".h-cursor").setAttribute("x2", x);
      const phaseName = PHASE_NAMES[g.st?.state] || "Evening";
      card.querySelector(".h-status").textContent = off ? `Now: ${phaseName}` : `Now: ${phaseName} · ${pct}%`;
      card.querySelector(".h-sub").textContent = g.st?.attributes?.summary || "";
      const bedX = g.xOf(g.bed);
      const ticks = [[g.xOf(g.start), fmtMin(g.start)]];
      for (const m of [g.windStart, g.nlAt]) {
        const tx = g.xOf(m);
        if (tx - ticks.at(-1)[0] >= 42 && bedX - tx >= 42) ticks.push([tx, fmtMin(m)]);
      }
      if (bedX - ticks.at(-1)[0] >= 42) ticks.push([bedX, fmtMin(g.bed)]);
      card.querySelector(".h-ticks").innerHTML = ticks.map(([tx, label]) => `<text x="${tx.toFixed(0)}" y="86">${label}</text>`).join("");
    }

    _updateRoleLights(id, el) {
      const box = el.querySelector(".role-lights");
      if (!box || !this._config.roles) return;
      const wanted = ROUTINE_ROLES[id].map((r) => this._config.roles[r]).filter(Boolean);
      const nlRole = this._config.roles.nightlight;
      const items = allLights(this._hass, this._config)
        .filter((entry) => { const lbs = labelsOf(this._hass, entry); return wanted.some((w) => lbs.has(w)); })
        .map((entry) => [
          entry.entity_id,
          `${entityName(this._hass, entry.entity_id)}${(id === "evening" || id === "away") && labelsOf(this._hass, entry).has(nlRole) ? " · Nightlight" : ""}`,
        ])
        .sort((a, b) => a[1].localeCompare(b[1]));
      const sig = items.map(([entityId, text]) => `${entityId}=${text}`).join("\n");
      if (sig === box._sig) return;
      box._sig = sig;
      box.replaceChildren();
      const label = document.createElement("span");
      label.textContent = items.length ? "Lights:" : "No lights labelled for this routine yet.";
      box.appendChild(label);
      for (const [entityId, text] of items) {
        const chip = document.createElement("button");
        chip.className = "role-chip";
        chip.textContent = text;
        onActivate(chip, () => chip.dispatchEvent(new CustomEvent("hass-more-info", {
          detail: { entityId }, bubbles: true, composed: true,
        })));
        box.appendChild(chip);
      }
    }

    _update() {
      if (!this._hass) return;
      for (const [id, el] of this._blocks) {
        el.querySelector(".summary").textContent = this._summary(id);
        const h = el.querySelector(".horizon");
        if (h) this._updateHorizon(h);
        this._updateRoleLights(id, el);
      }
    }
  }

  // ---- Dimmers card --------------------------------------------------------

  // Each Hue dimmer as a block, like the routines: the lights it controls
  // (its area's, or ones chosen as chips) and the scenes its On button steps
  // through, set like a room's (drag the tiles, the eye leaves one out).
  // Kept by Hue-Lite for everyone; only admins can change them.
  //   {dimmers: [{id, name, area_id, area_name}], lights, scenes}
  // `lights` are every light it could control, `scenes` the scene tiles.
  class HueLiteDimmers extends HueLiteRoutines {
    static layoutKey = "hue_lite_dimmers";
    static title = "Dimmers";

    _validate(config) {
      if (!Array.isArray(config.dimmers)) throw new Error("dimmers is required");
      this._sets = new Map();
      this._spotSets = new Map();
      this._editing = null;
      this._picking = new Set();
    }

    _watching() {
      return this._config.lights || [];
    }

    _blocksConfig() {
      return this._config.dimmers.map((d) => ({
        ...d,
        icon: d.kind === "switch" ? "mdi:light-switch" : d.kind === "tap_dial" ? "mdi:dialpad" : "mdi:remote",
      }));
    }

    get _admin() {
      return Boolean(this._hass?.user?.is_admin);
    }

    _settings(id) {
      return shared.data?.dimmers[id] || {};
    }

    _controls(id) {
      const chosen = this._settings(id).lights || [];
      if (chosen.length) return chosen;
      const area = this._config.dimmers.find((d) => d.id === id)?.area_id;
      return this._config.lights.filter((l) => area && lightArea(this._hass, l) === area);
    }

    _spotControls(id) {
      return this._settings(id).spot || [];
    }

    _press(deviceId, button) {
      this._hass.callWS({ type: `${DOMAIN}/press`, device_id: deviceId, button })
        .catch((err) => toast(`Couldn't press button: ${err?.message || err?.code || err}`));
    }

    _lightChips(container, areaId, onToggle, datasetKey) {
      const sorted = [...this._config.lights].sort((a, b) => {
        const inA = areaId && lightArea(this._hass, a) === areaId ? 0 : 1;
        const inB = areaId && lightArea(this._hass, b) === areaId ? 0 : 1;
        return inA - inB;
      });
      for (const light of sorted) {
        const chip = document.createElement("button");
        chip.className = "chip";
        chip.dataset[datasetKey] = light;
        chip.innerHTML = `<ha-icon icon="mdi:check"></ha-icon><span></span>`;
        onActivate(chip, () => onToggle(light));
        container.appendChild(chip);
      }
    }

    _makeSceneSet(d, field, defaultField, show, hint) {
      const editKey = field === "scenes" ? d.id : `${d.id}:spot`;
      return new SceneSet(this, this._config.scenes, {
        save: (scenes) => setDimmer(this._hass, d.id, { [field]: scenes }),
        edit: () => {
          this._editing = this._editing === editKey ? null : editKey;
          this._arrange();
        },
        editor: (config) => openSceneEditor(this._hass, config, show, field === "scenes" ? this._controls(d.id) : this._spotControls(d.id)),
        hint,
        resetTitle: "Back to the default scenes; your own scenes stay as they are",
        usual: () => shared.data?.[defaultField] || { order: [], hidden: [] },
        keepOne: "A switch needs at least one scene to step through",
        numbered: true,
      });
    }

    // Physical device graphic + Controls chips + numbered scene cycle.
    _fillBody(render, body, d) {
      const isSwitch = d.kind === "switch";
      const isDial = d.kind === "tap_dial";
      body.innerHTML = `
        <div class="dimmer-top">
          <div class="remote${isDial ? " remote-dial" : ""}">
            ${isSwitch
              ? `<button class="r-btn r-toggle primary" data-btn="toggle" title="Toggle lights (quick flips step through scenes)"><span>I / O</span><small class="step-label">Toggle</small></button>`
              : isDial
                ? `<div class="dial-grid">
                     <button class="r-btn r-b1 primary" data-btn="1" title="Button 1: room scenes"><span>1 · Room</span><small class="step-label">Room</small></button>
                     <button class="r-btn r-b2" data-btn="2" title="Button 2: bedside / spot scenes"><span>2 · Spot</span><small class="spot-step-label">Spot</small></button>
                     <button class="r-btn r-b3" data-btn="3" title="Button 3: turn room and spot off"><span>3 · Off</span><small>Both off</small></button>
                     <button class="r-btn r-b4" data-btn="4" title="Button 4: turn other rooms off"><span>4 · Rest</span><small class="b4-label">Others</small></button>
                   </div>
                   <div class="dial-ring">
                     <button class="r-btn r-dial-down" data-btn="dial_down" title="Turn dial dimmer"><span>☀ −</span><small>Dial −</small></button>
                     <button class="r-btn r-dial-up" data-btn="dial_up" title="Turn dial brighter"><span>☀ +</span><small>Dial +</small></button>
                   </div>`
                : `<button class="r-btn r-on primary" data-btn="on" title="Press ON: step through scenes"><span>I · ON</span><small class="step-label">Next</small></button>
                   <button class="r-btn r-up" data-btn="up" title="Dim brighter"><span>☀ +</span><small>Dim +</small></button>
                   <button class="r-btn r-down" data-btn="down" title="Dim dimmer"><span>☀ −</span><small>Dim −</small></button>
                   <button class="r-btn r-off" data-btn="off" title="Turn lights off"><span>O · OFF</span><small>Off</small></button>`}
          </div>
          <div class="dimmer-controls">
            <div class="label">${isDial ? "Button 1 · Room" : "Controls"}</div>
            <div class="chips room-chips">
              <button class="chip area"><ha-icon icon="mdi:check"></ha-icon><span></span></button>
              <button class="chip pick-toggle"><span>Choose lights…</span></button>
            </div>
            ${isDial ? `
              <div class="label">Button 2 · Bedside / spot</div>
              <div class="chips spot-chips">
                <button class="chip spot-none"><ha-icon icon="mdi:check"></ha-icon><span>None until chosen</span></button>
                <button class="chip spot-pick-toggle"><span>Choose lights…</span></button>
              </div>
              <div class="label">Button 4 & options</div>
              <div class="chips dial-options">
                <button class="chip" data-b4="other_rooms"><ha-icon icon="mdi:check"></ha-icon><span>Other rooms</span></button>
                <button class="chip" data-b4="whole_home"><ha-icon icon="mdi:check"></ha-icon><span>Whole home</span></button>
                <button class="chip quick-off"><ha-icon icon="mdi:check"></ha-icon><span>Quick-off after 4s</span></button>
              </div>` : ""}
          </div>
        </div>
        <div class="label">${isDial ? "Button 1 steps through" : isSwitch ? "Quick flips step through" : "On steps through"}</div>`;
      for (const btn of body.querySelectorAll(".r-btn[data-btn]")) {
        onActivate(btn, () => this._press(d.id, btn.dataset.btn));
      }
      body.querySelector(".area span").textContent = d.area_name ? `Its area · ${d.area_name}` : "Its area (none)";
      onActivate(body.querySelector(".area"), () => setDimmer(this._hass, d.id, { lights: null }));
      onActivate(body.querySelector(".pick-toggle"), () => {
        if (this._picking.has(d.id)) this._picking.delete(d.id);
        else this._picking.add(d.id);
        this._arrange();
      });
      this._lightChips(body.querySelector(".room-chips"), d.area_id, (light) => {
        const chosen = this._settings(d.id).lights || [];
        const lights = chosen.includes(light) ? chosen.filter((l) => l !== light) : [...chosen, light];
        setDimmer(this._hass, d.id, { lights: lights.length ? lights : null });
      }, "id");
      const hint = isDial
        ? "Drag scenes into Button 1's order; quick presses step (or always step when Quick-off is off)."
        : isSwitch
          ? "Drag the scenes into the order quick flips step through; the eye leaves one out, the pencil changes or copies one."
          : "Drag the scenes into the order On steps through; the eye leaves one out, the pencil changes or copies one.";
      const mainSet = this._makeSceneSet(d, "scenes", "dimmer_default", { layouts: [], dimmers: [d.id] }, hint);
      body.appendChild(mainSet.grid);
      this._sets.set(d.id, mainSet);
      if (isDial) {
        onActivate(body.querySelector(".spot-none"), () => setDimmer(this._hass, d.id, { spot: null }));
        onActivate(body.querySelector(".spot-pick-toggle"), () => {
          const k = `${d.id}:spot`;
          if (this._picking.has(k)) this._picking.delete(k);
          else this._picking.add(k);
          this._arrange();
        });
        this._lightChips(body.querySelector(".spot-chips"), d.area_id, (light) => {
          const chosen = this._settings(d.id).spot || [];
          const spot = chosen.includes(light) ? chosen.filter((l) => l !== light) : [...chosen, light];
          setDimmer(this._hass, d.id, { spot: spot.length ? spot : null });
        }, "spotId");
        for (const chip of body.querySelectorAll("[data-b4]")) {
          onActivate(chip, () => setDimmer(this._hass, d.id, { button_4: chip.dataset.b4 }));
        }
        onActivate(body.querySelector(".quick-off"), () => {
          setDimmer(this._hass, d.id, { quick_off: this._settings(d.id).quick_off === false });
        });
        const spotLabel = document.createElement("div");
        spotLabel.className = "label";
        spotLabel.textContent = "Button 2 & dial floor scene";
        body.appendChild(spotLabel);
        const spotSet = this._makeSceneSet(
          d,
          "spot_scenes",
          "spot_default",
          { layouts: [], dimmers: [], spot_dimmers: [d.id] },
          "Button 2 steps through these (dial wakes into #1 after Button 2); twisting down at 1% shifts into #1."
        );
        body.appendChild(spotSet.grid);
        this._spotSets.set(d.id, spotSet);
      }
    }

    _shownCount(set) {
      return set ? set.scenes.order.filter((s) => !set.scenes.hidden.includes(s) && !(set.noColour && COLOUR_SCENE_IDS.has(s))).length : 0;
    }

    _summary(id) {
      const d = this._config.dimmers.find((x) => x.id === id);
      const settings = this._settings(id);
      const lights = settings.lights;
      const scenes = this._shownCount(this._sets.get(id));
      const controls = lights ? `${lights.length} light${lights.length === 1 ? "" : "s"}` : d?.area_name || "No area";
      if (d?.kind === "tap_dial" && settings.spot?.length) {
        return `${controls} · ${settings.spot.length} spot · ${scenes} scene${scenes === 1 ? "" : "s"}`;
      }
      return `${controls} · ${scenes} scene${scenes === 1 ? "" : "s"}`;
    }

    _sharedChanged() {
      this._arrange();
    }

    _registryChanged() {
      this._arrange();
    }

    _arrangeSet(set, saved, fallback, controls, editing) {
      set.sync(shared.data?.custom);
      set.noColour = controls.length > 0 && !mayShowColour(this._hass, controls);
      const editBtn = set.grid.querySelector(".edit");
      if (editBtn) editBtn.hidden = !this._admin;
      set.arrange(sceneOrder(set.ids, saved, fallback, () => true), editing);
      for (const { card } of set.tiles) card.inert = true;
      return this._shownCount(set);
    }

    _syncPicker(el, { pickKey, chosen, defaultSel, toggleSel, chipSelector, dataKey }) {
      const picking = this._picking.has(pickKey);
      el.querySelector(defaultSel).classList.toggle("on", !chosen.length);
      const toggle = el.querySelector(toggleSel);
      toggle.hidden = !this._admin;
      toggle.classList.toggle("on", picking);
      toggle.querySelector("span").textContent = picking ? "Hide lights" : "Choose lights…";
      for (const chip of el.querySelectorAll(chipSelector)) {
        const selected = chosen.includes(chip.dataset[dataKey]);
        chip.hidden = !picking && !selected;
        chip.classList.toggle("on", selected);
        chip.querySelector("span").textContent = entityName(this._hass, chip.dataset[dataKey]);
      }
    }

    _update() {
      if (!this._hass) return;
      for (const [id, el] of this._blocks) {
        for (const chip of el.querySelectorAll(".chip[data-id], .chip[data-spot-id]")) {
          const span = chip.querySelector("span");
          const next = entityName(this._hass, chip.dataset.id || chip.dataset.spotId);
          if (span.textContent !== next) span.textContent = next;
        }
        const set = this._sets.get(id);
        if (set) {
          const controls = this._controls(id);
          set.colour(!(controls.length > 0 && !mayShowColour(this._hass, controls)));
          const shownN = this._shownCount(set);
          el.querySelector(".step-label").textContent = `${shownN} scene${shownN === 1 ? "" : "s"}`;
        }
        const spotSet = this._spotSets.get(id);
        if (spotSet) {
          const controls = this._spotControls(id);
          spotSet.colour(!(controls.length > 0 && !mayShowColour(this._hass, controls)));
          const spotShownN = this._shownCount(spotSet);
          el.querySelector(".spot-step-label").textContent = `${spotShownN} scene${spotShownN === 1 ? "" : "s"}`;
        }
        el.querySelector(".summary").textContent = this._summary(id);
      }
    }

    // Shows each dimmer's lights and scenes as set (editable for admins).
    _arrange() {
      for (const [id, el] of this._blocks) {
        const settings = this._settings(id);
        el.querySelector(".remote").hidden = !this._admin;
        this._syncPicker(el, {
          pickKey: id, chosen: settings.lights || [], defaultSel: ".chip.area",
          toggleSel: ".pick-toggle", chipSelector: ".chip[data-id]", dataKey: "id",
        });
        if (el.querySelector(".spot-chips")) {
          this._syncPicker(el, {
            pickKey: `${id}:spot`, chosen: settings.spot || [], defaultSel: ".chip.spot-none",
            toggleSel: ".spot-pick-toggle", chipSelector: ".chip[data-spot-id]", dataKey: "spotId",
          });
          const b4 = settings.button_4 || "other_rooms";
          for (const chip of el.querySelectorAll("[data-b4]")) chip.classList.toggle("on", chip.dataset.b4 === b4);
          el.querySelector(".quick-off").classList.toggle("on", settings.quick_off !== false);
          el.querySelector(".b4-label").textContent = b4 === "whole_home" ? "All off" : "Others";
          el.querySelector(".r-b4").title = b4 === "whole_home" ? "Button 4: turn whole home off" : "Button 4: turn other rooms off";
        }
        for (const chip of el.querySelectorAll(".chip")) {
          chip.disabled = !this._admin && !chip.classList.contains("pick-toggle") && !chip.classList.contains("spot-pick-toggle");
          chip.setAttribute("aria-pressed", String(chip.classList.contains("on")));
        }
        const set = this._sets.get(id);
        if (set) {
          const shownN = this._arrangeSet(set, settings.scenes, shared.data?.dimmer_default, this._controls(id), this._admin && this._editing === id);
          el.querySelector(".step-label").textContent = `${shownN} scene${shownN === 1 ? "" : "s"}`;
        }
        const spotSet = this._spotSets.get(id);
        if (spotSet) {
          const spotShownN = this._arrangeSet(spotSet, settings.spot_scenes, shared.data?.spot_default, this._spotControls(id), this._admin && this._editing === `${id}:spot`);
          el.querySelector(".spot-step-label").textContent = `${spotShownN} scene${spotShownN === 1 ? "" : "s"}`;
        }
      }
      super._arrange();
    }

    _css() {
      return `
        ${DRAG_CSS}
        ${SCENES_CSS}
        .dimmer-top { display: flex; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
        .remote { width: 88px; flex: none; padding: 5px; border-radius: 14px; display: flex; flex-direction: column; gap: 4px;
                  background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.04);
                  border: 1px solid var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.14)); }
        .remote[hidden] { display: none; }
        .remote.remote-dial { width: 136px; border-radius: 18px; }
        .dial-grid, .dial-ring { display: grid; grid-template-columns: repeat(2, 1fr); gap: 4px; }
        .r-btn { border: 1px solid var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.12));
                 background: var(--ha-card-background, var(--card-background-color, #fff)); color: var(--primary-text-color);
                 border-radius: 8px; padding: 6px 4px; display: flex; flex-direction: column; gap: 1px; align-items: center; text-align: center; }
        .r-btn.primary { border-color: var(--primary-color); color: var(--primary-color);
                         background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.1); }
        .r-btn span { font-size: 11px; font-weight: 600; line-height: 14px; }
        .r-btn small { font-size: 9.5px; color: var(--secondary-text-color); line-height: 12px; }
        .dimmer-controls { flex: 1; min-width: 180px; display: flex; flex-direction: column; gap: 6px; }
        .label { font-size: 13px; font-weight: 500; line-height: 20px; color: var(--secondary-text-color); padding: 0 4px; }
        .chips { display: flex; flex-wrap: wrap; gap: 6px; }
        .chips .chip { border: 1px solid var(--divider-color, rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.12)); padding: 5px 12px 5px 10px;
                       color: var(--primary-text-color); --mdc-icon-size: 16px; }
        .chips .chip[hidden] { display: none; }
        .chips .chip ha-icon { display: none; }
        .chips .chip.on { color: var(--primary-color); border-color: transparent; background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.12); }
        .chips .chip.on ha-icon { display: inline-flex; }
        .chips .chip:disabled { cursor: default; }`;
    }
  }

  // ---- Scene editor & group light dialog ----------------------------------

  const hex = (rgb) => `#${rgb.map((c) => c.toString(16).padStart(2, "0")).join("")}`;
  // The drift slider's steps, in minutes.
  const DRIFT_STEPS = [1, 2, 3, 4, 5, 10, 15, 30, 60];
  const nearestStep = (minutes) =>
    DRIFT_STEPS.reduce((best, m, i) => (Math.abs(m - minutes) < Math.abs(DRIFT_STEPS[best] - minutes) ? i : best), 0);
  const rgbOf = (value) => [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16));
  function rgbToHs(rgb) {
    const [r, g, b] = rgb.map((v) => v / 255);
    const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    const s = max ? (d / max) * 100 : 0;
    const h = !d ? 0 : 60 * (max === r ? ((g - b) / d + (g < b ? 6 : 0)) : max === g ? (b - r) / d + 2 : (r - g) / d + 4);
    return [Math.round(h), Math.round(s)];
  }
  function hsToRgb(hDeg, sPct) {
    const h = ((hDeg % 360) + 360) % 360 / 360;
    const s = Math.max(0, Math.min(1, sPct / 100));
    const f = (n) => { const k = (n + h * 6) % 6; return Math.round(255 * (1 - s * Math.max(Math.min(k, 4 - k, 1), 0))); };
    return [f(5), f(3), f(1)];
  }
  function xyToRgb([x, y]) {
    if (!y) return [255, 255, 255];
    const Y = 1, X = (Y / y) * x, Z = (Y / y) * (1 - x - y);
    let r = X * 1.656492 - Y * 0.354851 - Z * 0.255038;
    let g = -X * 0.707196 + Y * 1.655397 + Z * 0.036152;
    let b = X * 0.051713 - Y * 0.121364 + Z * 1.01153;
    const m = Math.max(r, g, b, 1);
    const gamma = (u) => (u <= 0.0031308 ? 12.92 * u : 1.055 * (u ** (1 / 2.4)) - 0.055);
    return [r, g, b].map((v) => Math.max(0, Math.min(255, Math.round(gamma(Math.max(0, v / m)) * 255))));
  }

  function synthesizeGroupState(hass, lights, title) {
    const states = lights.map((id) => hass.states[id]).filter(Boolean);
    const on = states.filter((s) => s.state === "on");
    const unavailable = states.length > 0 && states.every((s) => s.state === "unavailable");
    const colour = mayShowColour(hass, lights);
    const rawModes = states.flatMap((s) => s.attributes.supported_color_modes || []);
    const hasTemp = rawModes.length === 0 || rawModes.includes("color_temp");
    const hasBrightness = rawModes.length === 0 || rawModes.some((m) => m !== "onoff");
    const bs = on.map((s) => s.attributes.brightness).filter((v) => typeof v === "number");
    const brightness = hasBrightness && on.length
      ? (bs.length ? Math.max(1, Math.min(255, Math.round(bs.reduce((a, b) => a + b, 0) / bs.length))) : 255) : undefined;
    const supported_color_modes = colour
      ? ["rgb", ...(hasTemp ? ["color_temp"] : [])]
      : hasTemp ? ["color_temp"] : hasBrightness ? ["brightness"] : ["onoff"];
    const minK = states.map((s) => s.attributes.min_color_temp_kelvin).filter(Number.isFinite);
    const maxK = states.map((s) => s.attributes.max_color_temp_kelvin).filter(Number.isFinite);
    const min_color_temp_kelvin = minK.length ? Math.min(...minK) : 2000;
    const max_color_temp_kelvin = maxK.length ? Math.max(...maxK) : 6500;
    const rgbs = on.map((s) => s.attributes.rgb_color).filter(Array.isArray);
    const rgb_color = rgbs.length ? average(rgbs).map(Math.round) : undefined;
    const hs_color = rgb_color ? rgbToHs(rgb_color) : undefined;
    const kelvins = on.map((s) => s.attributes.color_temp_kelvin).filter(Number.isFinite);
    const color_temp_kelvin = kelvins.length ? Math.round(kelvins.reduce((a, b) => a + b, 0) / kelvins.length)
      : Math.max(min_color_temp_kelvin, Math.min(max_color_temp_kelvin, 3000));
    const onlyTempOn = on.length > 0 && on.every((s) => s.attributes.color_mode === "color_temp");
    const color_mode = onlyTempOn && hasTemp ? "color_temp" : colour ? "rgb" : hasTemp ? "color_temp" : hasBrightness ? "brightness" : "onoff";
    return {
      entity_id: "light.hue_lite_group",
      state: unavailable ? "unavailable" : on.length ? "on" : "off",
      attributes: {
        friendly_name: title,
        brightness,
        color_mode,
        rgb_color,
        hs_color,
        color_temp_kelvin,
        min_color_temp_kelvin,
        max_color_temp_kelvin,
        supported_color_modes,
        supported_features: 0,
      },
      last_changed: "",
      last_updated: "",
      context: { id: "", parent_id: null, user_id: null },
    };
  }

  // Opens Home Assistant's native light controls (<more-info-light>) for a
  // room, label group, or Whole home bar, sending colour changes through Hue-Lite
  // (for Hue Gamut C saturation boost and white-bulb conversion) and warmth
  // changes as true Kelvin across every bulb in the group.
  async function openGroupMoreInfo(bar, lights, title) {
    if (!lights?.length || !bar._hass || bar._openingGroupDialog) return;
    bar._openingGroupDialog = true;
    try {
      if (!customElements.get("more-info-light")) {
        const helpers = await window.loadCardHelpers?.().catch(() => null);
        if (helpers?.importMoreInfoControl) {
          await Promise.resolve(helpers.importMoreInfoControl("light")).catch(() => {});
          await Promise.race([customElements.whenDefined("more-info-light"), new Promise((r) => setTimeout(r, 3000))]);
        }
      }
      const host = document.createElement("div");
      const root = host.attachShadow({ mode: "open" });
      root.innerHTML = `
        <style>
          ${FOCUS_CSS}
          dialog { border: none; border-radius: var(--ha-dialog-border-radius, 28px); padding: 0; box-sizing: border-box;
                   width: min(440px, calc(100vw - 32px)); max-height: calc(100vh - 32px);
                   background: var(--ha-card-background, var(--card-background-color, #fff)); color: var(--primary-text-color);
                   font-family: var(--paper-font-body1_-_font-family, inherit); }
          dialog::backdrop { background: rgba(0, 0, 0, 0.5); }
          .sheet { padding: 20px 24px 24px; }
          header { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
          h2 { flex: 1; margin: 0; font-size: 20px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
          button { border: none; background: none; font: inherit; cursor: pointer; color: var(--secondary-text-color);
                   width: 40px; height: 40px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; }
          button:hover { background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.08); }
          .fallback { font-size: 13px; color: var(--secondary-text-color); margin: 8px 0 0; line-height: 18px; }
        </style>
        <dialog>
          <div class="sheet">
            <header><h2></h2><button class="close" aria-label="Close"><ha-icon icon="mdi:close"></ha-icon></button></header>
            <div class="mount"></div>
          </div>
        </dialog>`;
      root.querySelector("h2").textContent = title;
      const dialog = root.querySelector("dialog");
      const mount = root.querySelector(".mount");
      let previewed = false;
      const currentPct = () => {
        const b = synthesizeGroupState(bar._hass, lights, title).attributes.brightness;
        return typeof b === "number" ? Math.max(1, Math.min(100, Math.round((b / 255) * 100))) : 100;
      };
      const callGroupService = async (domain, service, data = {}, target) => {
        if (domain !== "light") return bar._hass.callService(domain, service, data, target);
        if (service === "turn_off") return bar._hass.callService("light", "turn_off", {}, { entity_id: lights });
        if (service === "toggle") {
          const anyOn = lights.some((id) => bar._hass.states[id]?.state === "on");
          return bar._hass.callService("light", anyOn ? "turn_off" : "turn_on", {}, { entity_id: lights });
        }
        if (service === "turn_on") {
          const brightness = data.brightness_pct != null ? Math.max(1, Math.min(100, Math.round(data.brightness_pct)))
            : data.brightness != null ? Math.max(1, Math.min(100, Math.round((data.brightness / 255) * 100))) : null;
          if (data.rgb_color || data.hs_color || data.xy_color) {
            const rgb = data.rgb_color ? data.rgb_color.map((v) => Math.max(0, Math.min(255, Math.round(v))))
              : data.hs_color ? hsToRgb(data.hs_color[0], data.hs_color[1]) : xyToRgb(data.xy_color);
            previewed = true;
            return bar._hass.callWS({ type: `${DOMAIN}/preview_scene`, lights, colours: [{ rgb, brightness: brightness ?? currentPct() }] });
          }
          if (data.color_temp_kelvin != null || data.color_temp != null) {
            const kelvin = Math.max(2000, Math.min(6500, Math.round(data.color_temp_kelvin ?? 1000000 / data.color_temp)));
            previewed = true;
            return bar._hass.callWS({
              type: `${DOMAIN}/preview_scene`,
              lights,
              kelvin,
              colours: [{ rgb: [255, 180, 100], brightness: brightness ?? currentPct() }],
            });
          }
          if (brightness !== null) return bar._hass.callService(DOMAIN, "set_brightness", { brightness_pct: brightness }, { entity_id: lights });
          return bar._hass.callService("light", "turn_on", {}, { entity_id: lights });
        }
        return bar._hass.callService(domain, service, data, target);
      };
      let lastHass = null;
      let cachedProxy = null;
      const proxyHass = () => {
        if (bar._hass !== lastHass) {
          lastHass = bar._hass;
          cachedProxy = Object.assign(Object.create(bar._hass), bar._hass, { callService: callGroupService });
        }
        return cachedProxy;
      };
      let control = null;
      if (customElements.get("more-info-light")) {
        control = document.createElement("more-info-light");
        mount.appendChild(control);
      } else {
        const note = document.createElement("p");
        note.className = "fallback";
        note.textContent = "Home Assistant's light controls aren't available yet.";
        mount.appendChild(note);
      }
      const sync = () => {
        if (!control || !bar._hass) return;
        control.hass = proxyHass();
        control.stateObj = synthesizeGroupState(bar._hass, lights, title);
      };
      bar._syncGroupDialog = sync;
      sync();
      onActivate(root.querySelector(".close"), () => dialog.close());
      dialog.addEventListener("click", (ev) => { if (ev.target === dialog) dialog.close(); });
      dialog.addEventListener("close", () => {
        if (bar._syncGroupDialog === sync) bar._syncGroupDialog = null;
        if (previewed && bar._hass) {
          bar._hass.callWS({ type: `${DOMAIN}/end_preview`, lights, restore: false }).catch(() => {});
        }
        host.remove();
      });
      document.body.appendChild(host);
      dialog.showModal();
    } finally {
      bar._openingGroupDialog = false;
    }
  }

  // Opens the scene editor for a tile's config: one of your own scenes to
  // change, a copy of a built-in one, or (null) a new one, which is shown
  // where `show` says ({layouts, dimmers}: where it was made). Opened from
  // a block's scenes, its `lights` can try the colours (not a dimmer's).
  function openSceneEditor(hass, config, show, lights = null) {
    const id = config && isCustom(config.preset) ? config.preset : null;
    const mine = id && shared.data?.custom?.[id];
    const builtIn = config && BUILT_IN.find((p) => p.id === config.preset);
    let scene = { name: "", icon: "mdi:palette", drift_minutes: 3, colours: [{ rgb: [255, 170, 90], brightness: 70 }] };
    if (mine) {
      scene = { ...mine, colours: mine.rgb_colors.map((rgb, i) => ({ rgb, brightness: mine.colours[i][2] })) };
    } else if (builtIn) {
      const { rgb_colors: rgbs = [], brightness = [], drift_minutes: drift = 3 } = config.light || {};
      scene = {
        name: `Copy of ${builtIn.name}`.slice(0, 30),
        icon: builtIn.icon,
        drift_minutes: drift,
        colours: rgbs.map((rgb, i) => ({ rgb, brightness: brightness[i] || 70 })),
      };
    }
    if (config && !mine && !builtIn) return;
    const editor = document.createElement("hue-lite-scene-editor");
    document.body.appendChild(editor);
    editor.open(hass, id, scene, id ? null : show, lights);
  }

  // The dialog for making or changing one of your own scenes: a name, an
  // icon, and one to eight colours each with its own brightness, drifting
  // between them (with more than one). Vivid colours expand to Hue's gamut C
  // on Philips Hue colour bulbs.
  class HueLiteSceneEditor extends HTMLElement {
    open(hass, id, scene, show, lights) {
      this._hass = hass;
      this._id = id;
      this._show = show;
      this._lights = lights?.length ? lights : null;
      this._trying = false;
      this._value = { name: scene.name, icon: scene.icon };
      this._drift = scene.drift_minutes || 3;
      const colours = scene.colours?.length ? scene.colours : [{ rgb: [255, 170, 90], brightness: 70 }];
      this._colours = colours.slice(0, 8).map((c) => ({ rgb: [...c.rgb], brightness: c.brightness }));
      const root = this.attachShadow({ mode: "open" });
      root.innerHTML = `
        <style>
          ${FOCUS_CSS}
          dialog { border: none; border-radius: var(--ha-dialog-border-radius, 24px); padding: 24px; box-sizing: border-box;
                   width: min(440px, calc(100vw - 32px)); max-height: calc(100vh - 32px);
                   background: var(--ha-card-background, var(--card-background-color, #fff)); color: var(--primary-text-color);
                   font-family: var(--paper-font-body1_-_font-family, inherit); }
          dialog::backdrop { background: rgba(0, 0, 0, 0.5); }
          header { display: flex; align-items: center; gap: 12px; margin-bottom: 16px; }
          h2 { margin: 0; font-size: 20px; font-weight: 500; }
          .swatch { width: 40px; height: 40px; border-radius: 50%; background: var(--swatch); flex: none; }
          .label { font-size: 13px; font-weight: 500; color: var(--secondary-text-color); margin: 16px 0 6px; }
          .colours { display: grid; gap: 8px; }
          .row { display: flex; align-items: center; gap: 8px; height: 40px; }
          input[type="color"] { width: 40px; height: 32px; padding: 0; border: none; background: none; cursor: pointer; flex: none; }
          input[type="range"] { flex: 1; min-width: 0; accent-color: var(--primary-color); }
          .value { width: 48px; font-size: 13px; color: var(--secondary-text-color); text-align: right; flex: none; }
          button { border: none; background: none; font: inherit; font-size: 14px; cursor: pointer; color: var(--primary-color);
                   display: inline-flex; align-items: center; gap: 4px; padding: 8px 12px; border-radius: 18px; --mdc-icon-size: 20px; }
          button:hover { background: rgba(var(--rgb-primary-text-color, 33, 33, 33), 0.06); }
          .more { margin-top: 4px; }
          [hidden] { display: none !important; }
          button:disabled { opacity: 0.5; cursor: default; }
          .try { display: flex; align-items: center; gap: 8px; margin-top: 12px; font-size: 14px; cursor: pointer; }
          .try input { width: 18px; height: 18px; margin: 0; accent-color: var(--primary-color); }
          .try span { font-size: 12px; color: var(--secondary-text-color); }
          .remove { padding: 6px; color: var(--secondary-text-color); }
          .error { color: var(--error-color, #db4437); font-size: 13px; min-height: 18px; margin-top: 8px; }
          .actions { display: flex; align-items: center; gap: 4px; margin-top: 8px; }
          .actions .space { flex: 1; }
          .delete { color: var(--error-color, #db4437); }
          .save { background: var(--primary-color); color: var(--text-primary-color, #fff); }
          .save:hover { background: var(--primary-color); filter: brightness(1.08); }
        </style>
        <dialog>
          <header><div class="swatch"></div><h2></h2></header>
          <ha-form></ha-form>
          <div class="label">Colours</div>
          <div class="colours"></div>
          <button class="more"><ha-icon icon="mdi:plus"></ha-icon><span>Add a colour</span></button>
          <div class="label">Brightness</div>
          <div class="row"><input class="all" type="range" min="1" max="100" step="1" aria-label="Brightness of every colour"><span class="value all-value"></span></div>
          <div class="drift">
            <div class="label">Drift between them</div>
            <div class="row"><input type="range" min="0" max="${DRIFT_STEPS.length - 1}" step="1" aria-label="Minutes per step"><span class="value"></span></div>
          </div>
          <label class="try"><input type="checkbox">Try on the lights<span>· they leave their scene</span></label>
          <div class="error" role="alert"></div>
          <div class="actions">
            <button class="delete"></button><span class="space"></span>
            <button class="cancel">Cancel</button><button class="save">Save</button>
          </div>
        </dialog>`;
      const $ = (sel) => root.querySelector(sel);
      this._dialog = $("dialog");
      $("h2").textContent = id ? "Change scene" : "New scene";
      const form = $("ha-form");
      form.hass = hass;
      form.schema = [{ name: "name", required: true, selector: { text: {} } }, { name: "icon", selector: { icon: {} } }];
      form.computeLabel = (field) => ({ name: "Name", icon: "Icon" })[field.name];
      form.data = this._value;
      form.addEventListener("value-changed", (ev) => { this._value = { ...this._value, ...ev.detail.value }; form.data = this._value; });

      const drift = $(".drift input");
      drift.value = nearestStep(this._drift);
      drift.addEventListener("input", () => { this._drift = DRIFT_STEPS[Number(drift.value)]; this._showValues(); });

      const all = $(".all");
      all.addEventListener("input", () => {
        this._scaling = this._scaling || this._colours.map((c) => c.brightness);
        const top = Math.max(...this._scaling);
        this._colours.forEach((c, i) => {
          c.brightness = Math.min(Math.max(Math.round((this._scaling[i] * Number(all.value)) / top), 1), 100);
        });
        this._showValues();
      });
      all.addEventListener("change", () => { this._scaling = null; });

      onActivate($(".more"), () => {
        const last = this._colours.at(-1);
        this._colours.push({ rgb: [...last.rgb], brightness: last.brightness });
        this._rows();
      });
      const remove = $(".delete");
      remove.hidden = !id;
      remove.textContent = "Delete";
      onActivate(remove, () => {
        if (remove.textContent === "Delete") remove.textContent = "Tap again to delete";
        else this._send({ type: `${DOMAIN}/delete_scene`, scene: id });
      });
      $(".try").hidden = !this._lights;
      $(".try input").addEventListener("change", (ev) => {
        this._trying = ev.target.checked;
        if (!this._trying && this._previewed) {
          clearTimeout(this._trial);
          this._previewed = false;
          this._tried = null;
          this._hass.callWS({ type: `${DOMAIN}/end_preview`, lights: this._lights, restore: true })
            .catch((err) => toast(`Couldn't put the lights back: ${err?.message || err?.code || err}`));
        } else {
          this._try();
        }
      });
      onActivate($(".cancel"), () => { if (this._mayDiscard()) this._dialog.close(); });
      this._dialog.addEventListener("cancel", (ev) => { if (!this._mayDiscard()) ev.preventDefault(); });
      onActivate($(".save"), () => this._save());
      this._dialog.addEventListener("close", () => {
        clearTimeout(this._trial);
        if (this._previewed) {
          this._hass.callWS({ type: `${DOMAIN}/end_preview`, lights: this._lights, restore: !this._saved })
            .catch((err) => toast(`Couldn't put the lights back: ${err?.message || err?.code || err}`));
        }
        this.remove();
      });
      this._rows();
      this._opened = this._snapshot();
      this._dialog.showModal();
    }

    _snapshot() {
      return JSON.stringify([this._value.name, this._value.icon, this._colours, this._drift]);
    }

    _mayDiscard() {
      return this._snapshot() === this._opened || window.confirm("Discard your changes to this scene?");
    }

    _rows() {
      const container = this.shadowRoot.querySelector(".colours");
      container.replaceChildren();
      this._colours.forEach((colour, i) => {
        const row = document.createElement("div");
        row.className = "row";
        row.innerHTML = `<input type="color"><input type="range" min="1" max="100" step="1"><span class="value"></span>
          <button class="remove"><ha-icon icon="mdi:close"></ha-icon></button>`;
        const [picker, slider] = row.querySelectorAll("input");
        picker.value = hex(colour.rgb);
        picker.setAttribute("aria-label", `Colour ${i + 1}`);
        picker.addEventListener("input", () => { colour.rgb = rgbOf(picker.value); this._showValues(); });
        slider.setAttribute("aria-label", `Brightness of colour ${i + 1}`);
        slider.addEventListener("input", () => { colour.brightness = Number(slider.value); this._showValues(); });
        const remove = row.querySelector(".remove");
        remove.setAttribute("aria-label", `Remove colour ${i + 1}`);
        remove.hidden = this._colours.length === 1;
        onActivate(remove, () => { this._colours.splice(i, 1); this._rows(); });
        container.appendChild(row);
      });
      this.shadowRoot.querySelector(".more").hidden = this._colours.length >= 8;
      this._showValues();
    }

    _showValues() {
      const root = this.shadowRoot;
      for (const [name, value] of Object.entries(sceneLook(this._colours.map((c) => c.rgb)))) this._dialog.style.setProperty(name, value);
      root.querySelectorAll(".colours .row").forEach((row, i) => {
        const { rgb, brightness } = this._colours[i];
        const slider = row.querySelector('input[type="range"]');
        slider.value = brightness;
        slider.style.accentColor = hex(shownColour(rgb));
        row.querySelector(".value").textContent = `${brightness}%`;
      });
      const top = Math.max(...this._colours.map((c) => c.brightness));
      const all = root.querySelector(".all");
      if (!this._scaling) all.value = top;
      root.querySelector(".all-value").textContent = `${this._scaling ? all.value : top}%`;
      root.querySelector(".drift").hidden = this._colours.length === 1;
      root.querySelector(".drift .value").textContent = `${this._drift} min`;
      this._try();
    }

    // While trying them on the lights, shows the colours there once they've
    // stopped changing for a moment (not at every step of a drag), and only
    // if they have changed.
    _try() {
      clearTimeout(this._trial);
      if (!this._trying || this._sending) {
        if (!this._trying) this._tried = null;
        return;
      }
      const colours = JSON.stringify(this._colours);
      if (colours === this._tried) return;
      this._trial = setTimeout(() => {
        this._tried = colours;
        this._previewed = true;
        this._hass.callWS({ type: `${DOMAIN}/preview_scene`, lights: this._lights, colours: this._colours })
          .catch((err) => toast(`Couldn't try the colours on the lights: ${err?.message || err?.code || err}`));
      }, 300);
    }

    _save() {
      const name = String(this._value.name || "").trim();
      if (!name || name.length > 30) {
        this.shadowRoot.querySelector(".error").textContent = name ? "Keep the name to 30 characters." : "Give it a name.";
        return;
      }
      const message = {
        type: `${DOMAIN}/save_scene`, name, icon: this._value.icon || "mdi:palette", colours: this._colours, drift_minutes: this._drift,
      };
      if (this._id) message.scene = this._id;
      else if (this._show) message.show = this._show;
      this._send(message);
    }

    async _send(message) {
      if (this._sending) return;
      this._sending = true;
      clearTimeout(this._trial);
      const buttons = this.shadowRoot.querySelectorAll(".save, .delete");
      for (const b of buttons) b.disabled = true;
      try {
        const result = await this._hass.callWS(message);
        const id = result?.id || this._id;
        if (message.type === `${DOMAIN}/save_scene`) {
          this._saved = this._trying;
          if (this._trying && id) this._hass.callService(DOMAIN, "apply_preset", { preset: id }, { entity_id: this._lights });
        }
        this._dialog.close();
      } catch (err) {
        this.shadowRoot.querySelector(".error").textContent = err?.code === "too_many"
          ? "There are too many scenes of your own: delete one first." : `Couldn't do that: ${err?.message || err}`;
      } finally {
        this._sending = false;
        for (const b of buttons) b.disabled = false;
      }
    }
  }

  // ---- Light card, for any dashboard ---------------------------------------

  // Hue-Lite's setup, asked for once per page (again if that failed, or forced).
  let setupAsked = null;
  function loadSetup(hass, force = false) {
    if (force || !setupAsked) {
      setupAsked = hass.callWS({ type: `${DOMAIN}/config` }).then(rememberSetup).catch((err) => {
        setupAsked = null;
        throw err;
      });
    }
    return setupAsked;
  }

  // The Lights dashboard's block for a light, a room (all its lights) or a
  // label group, with the same id, so it has the same scenes; null if there
  // are no such lights.
  function cardBlock(hass, setup, { entity, area, label }) {
    const lights = allLights(hass, setup);
    if (entity) {
      const entry = lights.find((x) => x.entity_id === entity);
      if (!entry) return null;
      const areaId = areaOf(hass, entry);
      const inArea = lightIds(hass, lights, (x) => areaOf(hass, x) === areaId);
      const meta = areaMeta(hass, areaId);
      const id = `${meta.id}${inArea.length <= 1 ? "" : `|${entity}`}`;
      return room(setup, id, undefined, meta.icon, [entity], { entity_id: [entity] }, areaShow(setup, meta.id, inArea));
    }
    if (area) {
      const inArea = lightIds(hass, lights, (x) => areaOf(hass, x) === area);
      const meta = areaMeta(hass, area);
      return inArea.length ? areaBlocks(setup, meta.id, meta.name, meta.icon, inArea, { area_id: area })[0] : null;
    }
    return labelBlock(hass, setup, lights, label, setup.labels.find((x) => x.label_id === label));
  }

  // One block of the Lights dashboard on any dashboard: a light, a room or a
  // label group, with its bar (switch, dim, Auto) over its scenes, which are
  // the Lights dashboard's for the same one.
  //   {entity: light.x} or {area: living_room} or {label: lamps}
  // While Home Assistant's starting (a phone reconnecting after a restart),
  // Hue-Lite or the lights may not be there yet: a card that can't be built
  // tries again every this many seconds, this many times (three minutes).
  const CARD_RETRY_S = 5;
  const CARD_TRIES = 36;

  class HueLiteLightCard extends HueLiteCard {
    setConfig(config) {
      if (!config.entity && !config.area && !config.label) throw new Error("Choose a light, a room or a label");
      clearTimeout(this._retryTimer);
      this._retryTimer = null;
      this._config = config;
      this._inner = null;
      this._token = null;
      this._tries = 0;
      this._build();
    }

    disconnectedCallback() {
      clearTimeout(this._retryTimer);
      this._retryTimer = null;
      this._token = null;
    }

    set hass(hass) {
      this._hass = hass;
      if (this._inner) this._inner.hass = hass;
      else if (!this._token) this._build();
    }

    getCardSize() {
      return 6;
    }

    async _build() {
      if (!this._hass || !this._config) return;
      const token = (this._token = {});
      const setup = await loadSetup(this._hass).catch(() => null);
      if (token !== this._token) return;
      const block = setup && cardBlock(this._hass, setup, this._config);
      if (!block) {
        const note = document.createElement("ha-card");
        note.style.padding = "16px";
        note.textContent = setup ? "No Hue-Lite lights there." : "Hue-Lite isn't set up.";
        this.replaceChildren(note);
        // Not built yet: try again in a while (unless the card's been set up afresh meanwhile).
        if (++this._tries < CARD_TRIES) {
          this._retryTimer = setTimeout(() => {
            if (token !== this._token) return;
            this._token = null;
            this._build();
          }, CARD_RETRY_S * 1000);
        }
        return;
      }
      // Folded or not is kept for each block (two cards sharing one key
      // would each save over the other's).
      this._inner = document.createElement("hue-lite-rooms");
      this._inner.setConfig({ type: "custom:hue-lite-rooms", rooms: [block], toolbar: false, layout_key: `hue_lite_card:${block.id}` });
      this._inner.hass = this._hass;
      this.replaceChildren(this._inner);
    }

    // A room with lights, or else a light, for the card picker's preview.
    static getStubConfig(hass) {
      const lights = Object.values(hass.entities || {}).filter((e) => e.entity_id.startsWith("light.") && hass.states[e.entity_id]);
      const area = sortedAreas(hass).find((a) => lights.some((e) => areaOf(hass, e) === a.area_id));
      return area ? { area: area.area_id } : { entity: lights[0]?.entity_id || "" };
    }

    static getConfigElement() {
      return document.createElement("hue-lite-light-card-editor");
    }
  }

  // The card's editor: a light, or a room, or a label (whichever was picked last).
  const CARD_TARGETS = ["entity", "area", "label"];

  class HueLiteLightCardEditor extends HTMLElement {
    setConfig(config) {
      this._config = config;
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      this._render();
    }

    _render() {
      if (!this._hass || !this._config) return;
      if (!this._form) {
        this._form = document.createElement("ha-form");
        const labels = { entity: "A light", area: "Or a room (all its lights)", label: "Or a label group" };
        this._form.computeLabel = (field) => labels[field.name];
        this._form.schema = [
          { name: "entity", selector: { entity: { filter: { domain: "light" } } } },
          { name: "area", selector: { area: {} } },
          { name: "label", selector: { label: {} } },
        ];
        this._form.addEventListener("value-changed", (ev) => {
          const value = ev.detail.value;
          const key = CARD_TARGETS.find((k) => value[k] && value[k] !== this._config[k]) || CARD_TARGETS.find((k) => value[k]);
          const config = { type: this._config.type, ...(key ? { [key]: value[key] } : {}) };
          this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
        });
        this.appendChild(this._form);
      }
      this._form.hass = this._hass;
      this._form.data = this._config;
    }
  }

  window.__hueLiteStrategy = HueLiteStrategy;
  for (const [tag, cls] of [
    ["ll-strategy-dashboard-hue-lite", HueLiteStrategy],
    ["hue-lite-light-card", HueLiteLightCard],
    ["hue-lite-light-card-editor", HueLiteLightCardEditor],
    ["hue-lite-light-bar", HueLiteLightBar],
    ["hue-lite-scene-tile", HueLiteSceneTile],
    ["hue-lite-rooms", HueLiteRooms],
    ["hue-lite-routines", HueLiteRoutines],
    ["hue-lite-dimmers", HueLiteDimmers],
    ["hue-lite-scene-editor", HueLiteSceneEditor],
  ]) {
    if (!customElements.get(tag)) customElements.define(tag, cls);
  }
  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "hue-lite-light-card")) {
    window.customCards.push({
      type: "hue-lite-light-card",
      name: "Hue-Lite light",
      description: "A light, room or label group as on the Lights dashboard: switch, dim, Auto and its scenes.",
      preview: true,
    });
  }

  // ---- Adding the dashboard ------------------------------------------------

  const STRATEGY = "custom:hue-lite";

  // The page's hass, once Home Assistant has it (or null after two minutes).
  async function pageHass() {
    for (let i = 0; i < 120; i++) {
      const hass = document.querySelector("home-assistant")?.hass;
      if (hass?.connection && hass.user) return hass;
      await new Promise((r) => setTimeout(r, 1000));
    }
    return null;
  }

  // Hue-Lite's Lights dashboard is added the first time an admin opens Home
  // Assistant after setting Hue-Lite up (unless its option's off), as
  // Settings → Dashboards → Add would, at /lights; a dashboard of Hue-Lite's
  // already there is found instead. Hue-Lite remembers, so it's only added
  // once, and only by one browser.
  async function addDashboard() {
    const hass = await pageHass();
    if (!hass?.user.is_admin) return;
    // A page opened while Home Assistant's starting can get here before
    // Hue-Lite's set up: keep asking for a while.
    let setup = null;
    for (let i = 0; i < 20 && !setup; i++) {
      setup = await loadSetup(hass).catch(() => null);
      if (!setup) await new Promise((r) => setTimeout(r, 15000));
    }
    if (!setup?.add_dashboard) return;
    const { claimed } = await hass.callWS({ type: `${DOMAIN}/claim_dashboard` }).catch(() => ({}));
    if (!claimed) return;
    try {
      const dashboards = await hass.callWS({ type: "lovelace/dashboards/list" });
      for (const d of dashboards) {
        const config = await hass.callWS({ type: "lovelace/config", url_path: d.url_path }).catch(() => null);
        if (config?.strategy?.type === STRATEGY) return;
      }
      const taken = dashboards.some((d) => d.url_path === "lights") || hass.panels?.lights;
      const urlPath = taken ? "hue-lite-lights" : "lights";
      await hass.callWS({
        type: "lovelace/dashboards/create", url_path: urlPath, allow_single_word: true, mode: "storage",
        title: "Lights", icon: "mdi:lightbulb-group", show_in_sidebar: true, require_admin: false,
      });
      await hass.callWS({ type: "lovelace/config/save", url_path: urlPath, config: { strategy: { type: STRATEGY } } });
    } catch (err) {
      // Give the claim back, so the next admin page load tries again.
      hass.callWS({ type: `${DOMAIN}/claim_dashboard`, release: true }).catch(() => {});
    }
  }

  // Brightness-only light.turn_on calls from Home Assistant sliders
  // (Overview, tile cards, more-info) on Hue-Lite lights go through
  // hue_lite.set_brightness, falling back to light.turn_on if Hue-Lite is unloaded.
  const ALLOWED_BRIGHTNESS_KEYS = new Set(["entity_id", "brightness", "brightness_pct"]);
  const toIds = (v) => (typeof v === "string" ? [v] : Array.isArray(v) ? v : null);

  function brightnessRedirect(hass, serviceData, target) {
    if (
      !knownLights || !hass?.services?.[DOMAIN]?.set_brightness
      || !serviceData || typeof serviceData !== "object" || Array.isArray(serviceData)
      || typeof serviceData.brightness_pct === "boolean" || typeof serviceData.brightness === "boolean"
    ) return null;
    const keys = Object.keys(serviceData).filter((k) => serviceData[k] !== undefined);
    const pctRaw = serviceData.brightness_pct != null ? Number(serviceData.brightness_pct) : null;
    const briRaw = serviceData.brightness != null ? Number(serviceData.brightness) : null;
    const valid = (pctRaw !== null || briRaw !== null)
      && (pctRaw === null || (Number.isFinite(pctRaw) && pctRaw > 0))
      && (briRaw === null || (Number.isFinite(briRaw) && briRaw > 0));
    const targetKeys = target && typeof target === "object"
      ? Object.keys(target).filter((k) => target[k] !== undefined) : [];
    const tIds = target?.entity_id !== undefined ? toIds(target.entity_id) : null;
    const dIds = serviceData.entity_id !== undefined ? toIds(serviceData.entity_id) : null;
    const ids = tIds || dIds;
    const sameTarget = !tIds || !dIds || (tIds.length === dIds.length && tIds.every((id, i) => id === dIds[i]));
    if (
      !valid || !keys.every((k) => ALLOWED_BRIGHTNESS_KEYS.has(k))
      || (serviceData.entity_id !== undefined && !dIds)
      || !targetKeys.every((k) => k === "entity_id") || !sameTarget
      || !ids?.length || !ids.every((id) => typeof id === "string" && knownLights.has(id))
    ) return null;
    const pct = pctRaw !== null
      ? Math.max(1, Math.min(100, Math.round(pctRaw)))
      : Math.max(1, Math.min(100, Math.round((briRaw / 255) * 100)));
    return { pct, ids };
  }

  function isUnloadedError(err) {
    return err?.code === "not_loaded"
      || err?.code === "service_not_found"
      || (err?.code === "service_validation_error" && err?.translation_key === "not_loaded")
      || (err?.code === "not_found" && (!err?.translation_key || err?.translation_key === "service_not_found"));
  }

  function hookCallService(hass) {
    const orig = hass?.callService;
    if (typeof orig !== "function" || orig._hueLiteHooked) return;
    const wrapped = function (domain, service, serviceData, target, notifyOnError, returnResponse) {
      const self = this || hass;
      const liveHass = (this?.services ? this : document.querySelector("home-assistant")?.hass) || self;
      if (domain === "light" && service === "turn_on") {
        const redirect = brightnessRedirect(liveHass, serviceData, target);
        if (redirect) {
          return Promise.resolve(
            orig.call(self, DOMAIN, "set_brightness", { brightness_pct: redirect.pct }, { entity_id: redirect.ids }, false, returnResponse),
          ).catch((err) => {
            if (isUnloadedError(err)) return orig.apply(self, arguments);
            if (notifyOnError !== false) toast(err?.message || err?.code || String(err));
            throw err;
          });
        }
      }
      return orig.apply(self, arguments);
    };
    wrapped._hueLiteHooked = true;
    try { hass.callService = wrapped; } catch (err) { /* non-writable hass */ }
  }

  let hookingSliders = null;
  let setupTries = 0;
  let lastSetupRefresh = 0;
  async function hookDefaultSliders(refresh = false) {
    const ready = await (hookingSliders = hookingSliders || pageHass());
    const hass = document.querySelector("home-assistant")?.hass || ready;
    if (!hass) return;
    hookCallService(hass);
    if (!hass.connection) return;
    const now = Date.now();
    const stale = refresh && now - lastSetupRefresh >= 30000;
    if (knownLights !== null && !stale) return;
    lastSetupRefresh = now;
    loadSetup(hass, stale).then(() => { setupTries = 0; }).catch((err) => {
      if (knownLights === null && setupTries < 4 && (err?.code === "not_loaded" || err?.code === "unknown_command")) {
        setTimeout(() => hookDefaultSliders(), 2000 * ++setupTries);
      }
    });
  }

  if (!window.hueLiteAddingDashboard) {
    window.hueLiteAddingDashboard = true;
    addDashboard();
    hookDefaultSliders();
    window.addEventListener("location-changed", () => hookDefaultSliders(true));
  }
})();
