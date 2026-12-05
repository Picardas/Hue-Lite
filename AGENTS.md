# AGENTS.md

How to work on Hue-Lite: for AI coding agents, and for anyone else. The
README covers what Hue-Lite does for its users.

Hue-Lite is a Home Assistant custom integration (domain `hue_lite`),
installed through HACS. It gives any lights Philips Hue's scenes and
routines. It has no dependencies beyond Home Assistant, and its dashboard is
one plain JavaScript file with no build step.

## Layout

Paths are in `custom_components/hue_lite/`, except `tests/` and `docs/`.

| Path | What's there |
| ---- | ------------ |
| `engine.py` | The core: settings, which scene each light is in, Auto, the clock, stored data (`_stored` checks everything loaded) |
| `const.py` | The settings (`SWITCHES`, `TIMES`, `NUMBERS`) and their defaults, the role labels, and the routines' timings |
| `shared.py` | What every dashboard shares (each room's scenes, the dimmers, your own scenes), mixed into `HueLite`, and checking it as it's loaded |
| `routines.py` | The evening routine, wake up, coming and going, Away, and catching up after a restart |
| `timeline.py` | Presets, colour scenes and the two timelines, as plain functions with no Home Assistant imports |
| `lights.py` | `Sender`: every light command goes through it, so Hue-Lite knows its own changes and commands don't queue up behind a slow bulb |
| `targets.py` | Which lights a target means, which are excluded, the area a light is in (`light_area`), whether a light is a wide-gamut Philips Hue bulb (`wide_gamut`), and who may control them |
| `dimmers.py` | Hue dimmer, Tap Dial and SONOFF ZBMINIR2 wall switch events (ZHA), and dashboard button presses |
| `dashboard.py` | Serves the script; the websocket commands the dashboard uses (the shared settings, `hue_lite/press`, and saving, trying and deleting your own scenes) |
| `services.py`, `services.yaml` | The actions, which check the caller's permissions |
| `switch.py`, `time.py`, `number.py`, `sensor.py`, `entity.py` | The entities: settings, and the routines' state |
| `config_flow.py`, `__init__.py` | Setup, options, migrations |
| `frontend/hue-lite.js` | The Lights dashboard: a strategy and its cards |
| `frontend/hue-lite-loader.js` | What every page loads: defines the dashboard strategy proxy synchronously (avoiding Home Assistant's 5-second timeout) and loads `hue-lite.js`, trying again if it doesn't arrive |
| `translations/en.json`, `icons.json` | Entity, option and action text; icons |
| `tests/` | pytest tests; `test_permissions.py` runs commands through Home Assistant's real websocket with real users; `tests/harness/index.html` renders the dashboard with a mock Home Assistant |
| `docs/deep-dimming.md` | Recorded Hue bulb floor tests and the repeatable test procedure |
| `docs/images/` | README screenshots |

## Checking a change

```bash
pip install -r requirements_test.txt   # pins Home Assistant's test tooling, so tests run against a known version
pytest
pip install ruff==0.17.6 && ruff check .   # the version CI uses; rules in pyproject.toml
```

- **CI:** every push runs the tests, ruff, hassfest and HACS's checks, and
  checks the dashboard script parses (see `.github/workflows/validate.yml`).
  The tests take about 10 seconds on Linux. Under WSL, keep the virtual
  environment on the Linux filesystem; on a Windows drive the tests take
  minutes.
- **Dashboard script:** there are no JavaScript tests. Serve the repository
  root (`python3 -m http.server --bind 127.0.0.1`) and open
  `/tests/harness/`. It takes `?dark`, `?user` (not an admin), `?unshared`,
  `?existing` and `?editor` (the scene editor, open), and exposes
  `window.dash` and `window.calls`.
- **Screenshots:** `tests/screenshots/index.html` renders the README's
  screenshots (`?view=edit|routines|dimmers&phone`). Take them with a
  headless browser at 520 px wide, e.g.
  `msedge --headless=new --window-size=520,1300 --screenshot=docs/images/edit-scenes.png "<page>?view=edit&phone"`
  (routines: 520×1400). The harness and this page copy each scene's
  colours; a test checks they're Hue-Lite's.
- **Real bulbs:** say plainly what hasn't been tried on real bulbs or a real
  Home Assistant. Recorded Hue bulb floor tests and the repeatable test
  procedure live in `docs/deep-dimming.md`.

## Conventions

- **Keep it like Hue: simple and decoupled.** Prefer fewer settings, and one
  clear behaviour over options.
- **Behaviour lives in Python.** The dashboard shows state and calls actions
  and websocket commands; it decides nothing itself.
- **Every behaviour change has a test.** Tests describe what happens from
  the user's side, one scenario per test, with comments narrating the steps.
  - Use conftest's `home` (a few lights, areas and labels) and its helpers:
    `tick`, `settle`, `on`, `ours`, `action`, `switch`, `press`, `sent`,
    `add_light`, `add_device`, `ws` (a websocket command), `change_options`,
    `after_dark`.
  - Light actions are recorded, not run, so a light's state only changes
    when a test sets it.
  - `ws()` checks a command against its schema first, as Home Assistant
    does. Tests of who may do what go through the real websocket with real
    users, in `tests/test_permissions.py` (`hass_ws_client`).
  - Change options with `change_options()`, which goes through the options
    flow and so reloads Hue-Lite; updating the entry directly doesn't.
  - Routine state that would leave lights wrong for more than a few minutes
    after a restart is stored, checked in `_stored`, and tested by
    restarting part-way.
- **Comments and docstrings** are plain English and say what happens, not
  how the code does it. Use British spelling (colour, behaviour).
- **Distrust stored data and the dashboard.** Check everything loaded from
  storage, and bound everything a websocket command accepts.
  - A command that controls lights for other people is admin-only.
  - Commands use `_with_hue_lite`.
- **Send light commands only through `Sender`.**
- **Areas and devices:** a light's area is `light_area` (its own, or its
  device's; a child device without one is in its parent's). Expect child
  devices wherever a device is looked up: they have no model of their own.
  The registry changes that make Hue-Lite look at exclusions again
  (`EXCLUDING_ENTITY_CHANGES`, `EXCLUDING_DEVICE_CHANGES`) stay in step with
  `excluded()`.
- **Python:** `import probatio as vol` (Home Assistant's validation library;
  `voluptuous` is only an alias of it). No `from __future__` imports: Home
  Assistant needs Python 3.14, which doesn't need them.
- **Migrations:** a config entry's go in `async_migrate_entry`, with
  `MINOR_VERSION` raised. Never raise `STORAGE_VERSION`: an older Hue-Lite
  couldn't load the data then. New stored data is optional and checked in
  `_stored` instead.
- **`manifest.json` has no requirements.** Don't add any.

## Adding things

- **A setting:**
  1. Add it to `SWITCHES`, `TIMES` or `NUMBERS` in `const.py`.
  2. Add its name to `translations/en.json` and its icon to `icons.json`.
  3. Put it on the dashboard: `routinesCard` or `settingsView` in
     `hue-lite.js`.
- **A built-in colour scene** (your own scenes need no code: they live in
  the Store, under `custom_scenes`, with ids starting `custom_`):
  1. Add it to `PALETTES` in `timeline.py`. Each colour is an xy value
     inside Hue's gamut C (a test checks) and a brightness; mix a few hues
     at different brightnesses, and give it a pace (`drift_minutes`). A
     vivid colour 85-95% of the way from white to gamut C's edge can have a
     richer one in `rich` (98% of the way, on the same line from white),
     which Hue bulbs get; leave soft colours, and those already past 95%,
     without. Not tried on real bulbs.
  2. Add it to `COLOUR_SCENES` and `howItWorks` in `hue-lite.js`.
  3. Add it to the options in `services.yaml`, and to the selector and the
     `apply_preset` description in `en.json`.
  4. Update the README's colour scenes table, the `presets` (and defaults
     `dimmer_default`, `spot_default`, `DEFAULT_ORDER`) in the harness and the
     screenshot page, and `DIMMER_DEFAULT` / `SPOT_DEFAULT` in
     `tests/test_shared.py`.
- **Renaming a scene:** add its old id to `RENAMED` in `shared.py`, so
  saved data and automations still find it.
- **Stored data:** add it to `_stored` and `_data` in `engine.py`, with a
  test that damaged data is left out.

## Releasing

- **Version:** bump `version` in `manifest.json` for every release.
  Browsers pick up a new script by itself: it's served versioned by its
  content.
- **Minimum Home Assistant version:** it's in `hacs.json` and the README.
  Change both together, along with the pin in `requirements_test.txt`.
- **README:** keep it matching what Hue-Lite does, screenshots included.
- **Commits:** sign them, and never skip hooks or signing.
- **Releases:** HACS installs GitHub releases. Push a signed tag
  (`vX.Y.Z`, or `vX.Y.Z-beta.N` for a pre-release) and publish a release for
  it with notes on what changed.
