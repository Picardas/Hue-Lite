"""Hue-Lite's engine: the settings, which scene each light is in, and
following the clock. The routines are in routines.py, the Hue dimmers in
dimmers.py, choosing lights in targets.py and sending them commands in
lights.py.

Each light Hue-Lite has put into a scene remembers it in `scenes`: Natural
light, the evening routine, a preset, a colour scene (whose colours drift),
one of your own scenes (`custom`, static or drifting like a colour scene), or
the wake-up fade-in. Picking another scene replaces it; changing the light
yourself or from an automation, or activating one of Home Assistant's own
scenes with it, forgets it. Turning a light off keeps its scene, so a light in
Natural light or the routine picks it up again when it comes back on. Dimming
a light in a scene keeps it there, at that level (`dimmed`), until a scene is
picked again.

A light is on Auto while the evening routine or wake up has it, or while it's
in `auto` (put there from its Auto button); those the routines take as if
they had their labels. Picking a scene for a light or changing it takes it
off Auto; turning it on or off doesn't.
"""

import asyncio
from collections.abc import Coroutine, Iterable, Mapping
from dataclasses import replace
from datetime import date, datetime, time, timedelta
import math
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_LABEL_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Context, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import (
    TrackStates,
    async_track_state_change_event,
    async_track_state_change_filtered,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from . import dimmers, shared
from .const import (
    CONF_DASHBOARD,
    CONF_DIMMERS,
    CONF_PRESENCE,
    DEFAULT_PRESENCE,
    DEFAULT_SETTINGS,
    DOMAIN,
    EVENING_PHASES,
    HUE_MIN_BRIGHTNESS,
    NAME,
    NATURAL,
    NUMBERS,
    ROLES,
    ROUTINE,
    STORAGE_KEY,
    STORAGE_VERSION,
    SWITCHES,
    TIMES,
    WAKE_UP,
    label_option,
)
from .lights import Sender, rgb_color
from .routines import Routines
from .shared import (
    CUSTOM_PREFIX,
    TILE_SCENES,
    SharedSettings,
    custom_scene,
    light_ids,
    scene_set,
    stored_dimmer,
)
from .targets import EXCLUDING_DEVICE_CHANGES, EXCLUDING_ENTITY_CHANGES, LIGHT, deep_dimming, excluded, resolve
from .timeline import (
    PALETTES,
    PRESETS,
    SCENE_CYCLE,
    Evening,
    EveningSettings,
    Light,
    Palette,
    SunTimes,
    Target,
    evening_routine,
    minutes,
    natural_light,
    next_scene,
    palette_from_stored,
)

type HueLiteConfigEntry = ConfigEntry[HueLite]

# A dimmer press this soon after the last steps on from it, though its lights
# haven't said they're on yet.
QUICK_PRESS = timedelta(seconds=4)

# Every scene a light can be in.
SCENES = TILE_SCENES | {ROUTINE, WAKE_UP}

# How long the scene editor keeps how the lights it's trying colours on were,
# in case it's never closed (the page went away).
PREVIEW_FOR = timedelta(minutes=30)


@callback
def async_get_loaded(hass: HomeAssistant) -> HueLite | None:
    """The running Hue-Lite, if it's set up."""
    entries: list[HueLiteConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


def _instant(value: Any) -> datetime | None:
    when = dt_util.parse_datetime(value) if isinstance(value, str) else None
    return when if when and when.tzinfo else None


def _mapping(data: Mapping[str, Any], key: str) -> dict[str, Any]:
    return value if isinstance(value := data.get(key), dict) else {}


def _setting_value(key: str, value: Any) -> Any:
    """Validate a stored setting against its type and range, or None if invalid."""
    if key in SWITCHES:
        return value if isinstance(value, bool) else None
    if key in TIMES:
        if not isinstance(value, str):
            return None
        try:
            parsed = time.fromisoformat(value)
        except ValueError:
            return None
        return parsed.strftime("%H:%M") if parsed.tzinfo is None else None
    if key in NUMBERS:
        _, low, high, _ = NUMBERS[key]
        if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
            return value
    return None


def _stored(data: Any) -> dict[str, Any]:
    """The stored settings, scenes and routine state."""
    data = data if isinstance(data, dict) else {}
    custom: dict[str, dict[str, Any]] = {}
    for k, v in _mapping(data, "custom_scenes").items():
        if isinstance(k, str) and k.startswith(CUSTOM_PREFIX) and (s := custom_scene(v)):
            custom[k] = s
            if len(custom) >= shared.MAX_CUSTOM:
                break
    tiles = TILE_SCENES | custom.keys()
    valid = SCENES | custom.keys()
    settings: dict[str, Any] = {}
    for k, v in _mapping(data, "settings").items():
        if (checked := _setting_value(k, v)) is not None:
            settings[k] = checked
    layouts: dict[str, dict[str, list[str]]] = {}
    for k, v in _mapping(data, "layouts").items():
        if isinstance(k, str) and k and (s := scene_set(v, tiles)):
            layouts[k] = s
            if len(layouts) >= shared.MAX_LAYOUTS:
                break
    return {
        "settings": settings,
        "scenes": {
            k: v
            for k, v in _mapping(data, "scenes").items()
            if isinstance(k, str) and k.startswith(f"{LIGHT}.") and isinstance(v, str) and v in valid
        },
        "custom_scenes": custom,
        "auto": light_ids(data.get("auto")),
        "mimicked": light_ids(data.get("mimicked")),
        "late": light_ids(data.get("late")),
        "late_until": _instant(data.get("late_until")),
        "dimmed": {
            k: v
            for k, v in _mapping(data, "dimmed").items()
            if isinstance(k, str)
            and k.startswith(f"{LIGHT}.")
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and math.isfinite(v)
            and 0 < v <= 100
        },
        "last_wake_up": _instant(data.get("last_wake_up")),
        "last_evening": _instant(data.get("last_evening")),
        "dashboard_added": bool(data.get("dashboard_added")),
        "layouts": layouts,
        "dimmers": {
            k: s
            for k, v in _mapping(data, "dimmers").items()
            if isinstance(k, str) and k and isinstance(v, dict) and (s := stored_dimmer(v, tiles))
        },
    }


def _own_light(state: State | None) -> dict[str, Any]:
    """light.turn_on data giving a light back the brightness and colour it
    had (as a colour temperature if it was in one)."""
    attributes = state.attributes if state else {}
    data: dict[str, Any] = {}
    if (brightness := attributes.get("brightness")) is not None:
        data["brightness"] = brightness
    if attributes.get("color_mode") == "color_temp" and attributes.get("color_temp_kelvin"):
        data["color_temp_kelvin"] = attributes["color_temp_kelvin"]
    elif xy := attributes.get("xy_color"):
        data["xy_color"] = list(xy)
    return data


class HueLite(SharedSettings):
    """Runs one Hue-Lite config entry."""

    natural: Target
    evening: Evening
    # The targets the sensors last showed.
    _shown: tuple[Target, Evening]

    def __init__(self, hass: HomeAssistant, entry: HueLiteConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.labels = {role: entry.options.get(label_option(role), spec[0]) for role, spec in ROLES.items()}
        self.presence: str = entry.options.get(CONF_PRESENCE, DEFAULT_PRESENCE)
        self.settings: dict[str, Any] = dict(DEFAULT_SETTINGS)
        # Light -> the scene it's in: NATURAL, ROUTINE, WAKE_UP, a preset, a colour scene or one of yours.
        self.scenes: dict[str, str] = {}
        # Lights put on Auto: the routines take them as if they had the
        # routines' labels (see async_set_auto).
        self.auto: set[str] = set()
        # Lights dimmed in their scene -> the share of the scene's brightness
        # they get (see async_set_brightness).
        self.dimmed: dict[str, float] = {}
        # Lights fading from how they were into the routine -> when they get
        # there; following leaves them alone until then (see ease). A light
        # dimmed while the routine brightens is held at that level until it
        # has (see async_set_brightness).
        self._easing: dict[str, datetime] = {}
        # Hue-Lite's entity ids by key, for the dashboard (filled in as they're added).
        self.entity_ids: dict[str, str] = {}
        self.device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=NAME, entry_type=DeviceEntryType.SERVICE)
        self.last_wake_up: datetime | None = None
        # When the evening routine last started, so a restart soon after
        # doesn't start it again (and take back lights changed since).
        self.last_evening: datetime | None = None
        # Shared by everyone's dashboard: each room's and light's scenes
        # ({order, hidden}, by the dashboard's key for them), and each Hue
        # dimmer's settings (by device id: the lights it controls instead of
        # its area, and its scenes).
        self.layouts: dict[str, dict[str, list[str]]] = {}
        self.dimmer_settings: dict[str, dict[str, Any]] = {}
        # The target each followed scene's lights were last moved to.
        self.followed: dict[str, Target] = {}
        self.sender = Sender(hass)
        self.routines = Routines(self)
        self.use_dimmers: bool = entry.options.get(CONF_DIMMERS, True)
        # Whether to add the Lights dashboard, and whether it's been added
        # (once: one that's deleted stays deleted, until the option's turned
        # off and on again).
        self.use_dashboard: bool = entry.options.get(CONF_DASHBOARD, True)
        self.dashboard_added = False
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._sun: tuple[date, SunTimes] | None = None
        self._listeners: list[CALLBACK_TYPE] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._unwatch: CALLBACK_TYPE | None = None
        self._watched: frozenset[str] = frozenset()
        # Each light's brightness when it was last turned off, to tell a plain
        # switch-on from one at a brightness of someone's own.
        self._off_brightness: dict[str, int] = {}
        # Your own scenes, as stored (by id), their cached dashboard payload,
        # and every colour scene (the built-in ones and yours; a static one of
        # yours is a one-colour one).
        self.custom: dict[str, dict[str, Any]] = {}
        self._shared_custom: dict[str, dict[str, Any]] = {}
        self.palettes: dict[str, Palette] = dict(PALETTES)
        # Each colour scene's drift step its bulbs were last moved on at.
        self._drifted: dict[str, int] = {}
        # Lights that were off when their scene changed: they get it as it
        # is now when they're next switched on.
        self._stale: set[str] = set()
        # Lights that have just come back on, to be sent their scenes' lights.
        self._picking_up: set[str] = set()
        # The scene the next scene was last for these lights, and when.
        self._stepped: dict[tuple[str, ...], tuple[str, datetime]] = {}
        # When each light was last switched off from a dimmer or wall switch,
        # so flipping back on before bulbs report off turns them back on.
        self._turned_off: dict[str, datetime] = {}
        # Each light's last percentage sent by step dimming (and when, starting raw
        # brightness, and levels sent in this burst), so rapid presses step on
        # before bulbs report back while external changes still win.
        self._dial_level: dict[str, tuple[int, datetime, int, set[int]]] = {}
        # Which target ('room' or 'spot') each Tap Dial most recently acted on,
        # and when each dial last twisted Down (for pausing at the floor).
        self._dial_target: dict[str, str] = {}
        self._dial_down_at: dict[str, datetime] = {}
        # Lights the scene editor's trying colours on -> how they were (their
        # scene, whether on Auto, dimmed level, state), and until when that's kept.
        self._previewed: dict[str, tuple[str, bool, float | None, State | None]] = {}
        self._preview_until = dt_util.utcnow()

    # ---- Lifecycle -----------------------------------------------------------

    async def async_load(self) -> None:
        """Load the saved settings and scenes, and work out where the timelines are."""
        data = _stored(await self._store.async_load())
        self.custom = data["custom_scenes"]
        self._custom_changed()
        self.settings.update(data["settings"])
        self.last_wake_up = data["last_wake_up"]
        self.layouts, self.dimmer_settings = data["layouts"], data["dimmers"]
        self.dashboard_added = data["dashboard_added"] and self.use_dashboard
        self.natural, self.evening = self._targets(dt_util.now())
        self.followed = {NATURAL: self.natural, ROUTINE: self.evening}
        self._shown = (self.natural, self.evening)
        # Lights excluded since are let go. If bedtime passed while Home
        # Assistant was down, the routine's (and Away's) are faded out or let
        # go once it's started (see Routines.catch_up).
        self.scenes = {light: scene for light, scene in data["scenes"].items() if not self.excluded(light)}
        self.auto = {light for light in data["auto"] if not self.excluded(light)}
        self.dimmed = {light: level for light, level in data["dimmed"].items() if light in self.scenes}
        self.routines.mimicked = {light for light in data["mimicked"] if not self.excluded(light)}
        self.routines.late = {light for light in data["late"] if not self.excluded(light)}
        self.routines.late_until = data["late_until"] if self.routines.late else None
        self.last_evening = data["last_evening"]

    @callback
    def async_start(self) -> None:
        """Start following the clock, the lights in scenes, Home Assistant's
        own scenes, the registries, the routines and the dimmers."""
        bus = self.hass.bus
        self._unsubs += [
            async_track_time_change(self.hass, self._tick, second=0),
            async_track_state_change_filtered(
                self.hass, TrackStates(False, set(), {"scene"}), self._scene_activated
            ).async_remove,
            bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._entity_registry_updated),
            bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_registry_updated),
            bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, self._release_excluded),
            bus.async_listen(lr.EVENT_LABEL_REGISTRY_UPDATED, self._check_labels),
            *self.routines.async_start(),
        ]
        if self.use_dimmers:
            self._unsubs.append(dimmers.async_listen(self))
        self._watch_lights()
        self._check_labels()

    @callback
    def async_stop(self) -> None:
        for unsub in (*self._unsubs, self._unwatch):
            if unsub:
                unsub()
        self._unsubs.clear()
        self._unwatch = None
        self._watched = frozenset()
        self.routines.async_stop()

    def _data(self) -> dict[str, Any]:
        return {
            "settings": self.settings,
            "scenes": dict(sorted(self.scenes.items())),
            "auto": sorted(self.auto),
            "dimmed": dict(sorted(self.dimmed.items())),
            "last_wake_up": self.last_wake_up.isoformat() if self.last_wake_up else None,
            "layouts": self.layouts,
            "dimmers": self.dimmer_settings,
            "dashboard_added": self.dashboard_added,
            "custom_scenes": self.custom,
            "mimicked": sorted(self.routines.mimicked),
            "late": sorted(self.routines.late),
            "late_until": (
                self.routines.late_until.isoformat() if self.routines.late and self.routines.late_until else None
            ),
            "last_evening": self.last_evening.isoformat() if self.last_evening else None,
        }

    @callback
    def save(self) -> None:
        self._store.async_delay_save(self._data, 5)

    async def async_save(self) -> None:
        await self._store.async_save(self._data())

    @callback
    def spawn(self, target: Coroutine[Any, Any, None]) -> None:
        """Run light commands in the background (stopped with the entry)."""
        self.entry.async_create_background_task(self.hass, target, f"{DOMAIN} lights")

    # ---- Entities ------------------------------------------------------------

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call `update` whenever the timelines or scenes change."""
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    @callback
    def async_set_setting(self, key: str, value: Any) -> None:
        """Change a setting; the timelines, routines and sensors follow
        straight away. Setting one to what it is already does nothing, so
        an automation switching the evening routine on again doesn't take
        back the lights moved out of it."""
        if self.settings[key] == value:
            return
        self.settings[key] = value
        self.save()
        self._refresh()
        self.routines.setting_changed(key, value)
        self._notify()

    @callback
    def _check_labels(self, _event: Event | None = None) -> None:
        """Raise a Repairs issue for a role whose label has been deleted (that
        role then has no lights), and clear it once there's a label again."""
        registry = lr.async_get(self.hass)
        for role, label_id in self.labels.items():
            issue_id = f"missing_label_{role}"
            if registry.async_get_label(label_id):
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            else:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="missing_label",
                    translation_placeholders={"role": ROLES[role][1]},
                )

    # ---- Choosing lights -----------------------------------------------------

    @callback
    def lights(self, target: Mapping[str, Any] | None = None, reachable: bool = True) -> list[str]:
        """The lights a target means; see targets.resolve."""
        return resolve(self.hass, target, self.labels["exclude"], reachable)

    def labelled(self, role: str) -> list[str]:
        """The lights with a role's label (Evening, Wake up, ...)."""
        return self.lights({ATTR_LABEL_ID: [self.labels[role]]})

    def routine_lights(self, role: str, reachable: bool = True) -> list[str]:
        """The lights a routine ("evening" or "wake_up") takes: those with its
        label, and those on Auto (with `reachable` off, unavailable ones too)."""
        return self.lights({ATTR_LABEL_ID: [self.labels[role]], ATTR_ENTITY_ID: sorted(self.auto)}, reachable)

    def excluded(self, entity_id: str) -> bool:
        return excluded(self.hass, entity_id, self.labels["exclude"])

    def on(self, lights: list[str]) -> list[str]:
        return [entity_id for entity_id in lights if self.hass.states.is_state(entity_id, STATE_ON)]

    def _recently_off(self, light: str, now: datetime) -> bool:
        return (off_at := self._turned_off.get(light)) is not None and now - off_at < QUICK_PRESS

    def _fresh_dial(self, light: str, now: datetime) -> bool:
        return (last := self._dial_level.get(light)) is not None and now - last[1] < QUICK_PRESS

    def lit(self, lights: list[str]) -> list[str]:
        """Lights that are on (or freshly woken by a dial) and weren't just
        switched off from a switch."""
        now = dt_util.utcnow()
        return [
            light
            for light in lights
            if not self._recently_off(light, now)
            and (self.hass.states.is_state(light, STATE_ON) or self._fresh_dial(light, now))
        ]

    # ---- Auto ----------------------------------------------------------------

    def on_auto(self) -> list[str]:
        """The lights on Auto: put on it, or held by the evening routine or
        wake up now."""
        return sorted(self.auto.union(light for light, scene in self.scenes.items() if scene in (ROUTINE, WAKE_UP)))

    @callback
    def async_set_auto(self, lights: list[str], auto: bool) -> None:
        """Put lights on Auto, or take them off it. Put on it, a light does
        what the routines ask, whether or not it has their labels: it leaves
        the scene it was in and straight away matches them, joining the
        evening routine or wake up if one's running and going off if not.
        So does one on Auto already (switched on by hand since, say), unless
        a routine has it. Taken off, it leaves the routine or wake up holding
        it, staying as it is; its labels still count next time."""
        lights = [light for light in lights if not self.excluded(light)]
        held = [light for light in lights if self.scenes.get(light) in (ROUTINE, WAKE_UP)]
        if auto:
            joining = [light for light in lights if light not in held]
            asking = self.routines.asking
            changed = self._set_auto(lights, True) | self._put(joining, asking)
            if joining:
                self.spawn(self.routines.match(asking, joining))
        else:
            changed = self._set_auto(lights, False) | self._put(held, "")
        if changed:
            self._changed()

    def _set_auto(self, lights: list[str], auto: bool) -> bool:
        """Add lights to `auto` or remove them; whether that changed it."""
        before = len(self.auto)
        if auto:
            self.auto.update(lights)
        else:
            self.auto.difference_update(lights)
        return len(self.auto) != before

    # ---- Scenes --------------------------------------------------------------

    def is_scene(self, scene: str) -> bool:
        """Whether a preset, a colour scene or one of your own has this id."""
        return scene in PRESETS or scene in self.palettes

    def scene_named(self, scene: str) -> str:
        """A scene's id from its id or, for one of your own, its name (either
        ignoring case and spaces at either end; an id comes first), or
        `scene` as it is when there's no such scene."""
        name = scene.strip().casefold()
        if self.is_scene(name):
            return name
        return next((scene_id for scene_id, s in self.custom.items() if s["name"].casefold() == name), scene)

    @callback
    def _custom_changed(self) -> None:
        """Your own scenes changed: work out the colour scenes and dashboard
        payload again (a new one drifts from its next step), and update the
        sensors, which list them."""
        self._shared_custom = {
            scene_id: {**scene, "rgb_colors": [rgb_color((x, y)) for x, y, _ in scene["colours"]]}
            for scene_id, scene in self.custom.items()
        }
        self.palettes = {**PALETTES, **{scene_id: palette_from_stored(scene) for scene_id, scene in self.custom.items()}}
        self._drifted = {scene: self._drifted.get(scene, self._drift_step(p)) for scene, p in self.palettes.items()}
        self._notify()

    def in_scene(self, scene: str) -> list[str]:
        """The lights in a scene (NATURAL, ROUTINE, WAKE_UP, a preset, a colour scene or one of yours)."""
        return sorted(light for light, current in self.scenes.items() if current == scene)

    def target(self, scene: str) -> Target:
        """Where a followed scene (NATURAL or ROUTINE) is, and the light it wants now."""
        return self.natural if scene == NATURAL else self.evening

    @callback
    def set_scene(self, lights: list[str], scene: str, *, leave_auto: bool = False) -> None:
        """Lights are now in `scene`, or with '' in none (changed, or done
        with). With `leave_auto` they come off Auto too: someone picked a
        scene for them or changed them. Excluded lights are never kept in
        one: named in an action they're set once, not followed."""
        left = leave_auto and self._set_auto(lights, False)
        if self._put(lights, scene) or left:
            self._changed()

    def _put(self, lights: list[str], scene: str) -> bool:
        """Put lights in `scene` ('' for none), at its full brightness;
        whether any changed."""
        changed = False
        for light in lights:
            self._turned_off.pop(light, None)
            self._dial_level.pop(light, None)
            if self.dimmed.pop(light, None) is not None:
                changed = True
            # Changed meanwhile, it's no longer as it was before colours were
            # tried on it.
            self._previewed.pop(light, None)
            if self.scenes.get(light, "") == scene or (scene and self.excluded(light)):
                continue
            changed = True
            self._easing.pop(light, None)
            if scene:
                self.scenes[light] = scene
            else:
                del self.scenes[light]
        return changed

    @callback
    def _changed(self) -> None:
        """The scenes or Auto changed: save them, follow the lights now in
        them, and update the sensors."""
        self.save()
        self._watch_lights()
        self._notify()

    @callback
    def switch_off_still_in(self, lights: list[str], scene: str, transition: float) -> None:
        """A routine is done with lights it put in `scene`: those still in it
        (not changed, or given another scene, since) leave it, and the ones
        that are on fade out over `transition` seconds."""
        lights = [light for light in lights if self.scenes.get(light) == scene]
        self.set_scene(lights, "")
        if on := self.on(lights):
            self.spawn(self.sender.call("turn_off", on, transition=transition))

    def current_scene(self, lights: list[str]) -> str:
        """The scene every light that's lit is in, or '' when none are lit or
        they're in different scenes (or none)."""
        scenes = {self.scenes.get(light, "") for light in self.lit(lights)}
        return scenes.pop() if len(scenes) == 1 else ""

    async def async_preset(self, lights: list[str], preset: str, parent: Context | None = None) -> None:
        """Someone picked a preset, a colour scene or one of yours: the lights leave Auto
        and go into it."""
        if not lights:
            return
        self.set_scene(lights, preset, leave_auto=True)
        await self.apply(preset, lights, 0.4, parent)

    async def async_natural_light(self, lights: list[str], follow: bool = True, parent: Context | None = None) -> None:
        """Someone picked Natural light: the lights leave Auto, go into it
        and turn on. With follow off, the ones in it are taken out instead
        (leaving other scenes and Auto alone)."""
        if not follow:
            self.set_scene([light for light in lights if self.scenes.get(light) == NATURAL], "")
        elif lights:
            self.set_scene(lights, NATURAL, leave_auto=True)
            await self.apply(NATURAL, lights, 2, parent)

    async def async_next_scene(
        self, lights: list[str], parent: Context | None = None, cycle: list[str] | None = None
    ) -> None:
        """Like pressing a Hue dimmer's On button again: the next scene in
        `cycle` (by default Natural light, then the presets), and round.
        Lights that are off, or in something not in it, go to its first. A
        press soon after the last, before the bulbs have said they're on,
        steps on from the scene that one picked rather than starting again."""
        scenes = list(SCENE_CYCLE if cycle is None else cycle)
        if not lights or not scenes:
            return
        key, now = tuple(sorted(lights)), dt_util.utcnow()
        lit = self.lit(lights)
        current = self.current_scene(lights)
        last = self._stepped.get(key)
        if (
            last
            and not lit
            and now - last[1] < QUICK_PRESS
            and all(self.scenes.get(light) == last[0] for light in lights if not self.excluded(light))
        ):
            current = last[0]
        scene = next_scene(current, scenes)
        self._stepped = {k: v for k, v in self._stepped.items() if now - v[1] < QUICK_PRESS}
        self._stepped[key] = (scene, now)
        if scene == NATURAL:
            await self.async_natural_light(lights, parent=parent)
        else:
            await self.async_preset(lights, scene, parent)

    async def async_turn_off_from_switch(self, lights: list[str], parent: Context | None = None) -> None:
        """Turn lights off from a dimmer, wall switch or Tap Dial, resetting
        scene stepping and taking them off Auto."""
        if not lights:
            return
        self.async_set_auto(lights, False)
        now = dt_util.utcnow()
        light_set = set(lights)
        self._stepped = {k: v for k, v in self._stepped.items() if not light_set.intersection(k)}
        self._turned_off = {k: v for k, v in self._turned_off.items() if now - v < QUICK_PRESS}
        for light in lights:
            self._turned_off[light] = now
            self._dial_level.pop(light, None)
        await self.sender.call("turn_off", lights, parent=parent, transition=1)

    async def async_toggle_scene(
        self, lights: list[str], parent: Context | None = None, cycle: list[str] | None = None, *, quick_off: bool = True
    ) -> None:
        """Wall-switch or single-button toggle: when off, turn on to the first
        scene in `cycle`; when on, step to the next scene if flipped again
        within `QUICK_PRESS` (or whenever `quick_off` is off), otherwise turn
        off. With only one scene shown, pressing while on turns off (or stays
        in that scene when `quick_off` is off)."""
        if not lights:
            return
        scenes = list(SCENE_CYCLE if cycle is None else cycle)
        if not scenes:
            return
        key, now = tuple(sorted(lights)), dt_util.utcnow()
        is_on = bool(self.lit(lights))
        last = self._stepped.get(key)
        in_quick_step = last is not None and now - last[1] < QUICK_PRESS and last[0] in scenes
        recently_on = (
            in_quick_step
            and not any(self._recently_off(light, now) for light in lights)
            and all(self.scenes.get(light) == last[0] for light in lights if not self.excluded(light))
        )
        if recently_on and len(scenes) == 1 and quick_off:
            await self.async_turn_off_from_switch(lights, parent)
        elif not is_on or (recently_on and len(scenes) > 1):
            await self.async_next_scene(lights, parent, scenes)
        elif not quick_off:
            if len(scenes) == 1 and self.current_scene(lights) == scenes[0]:
                return
            await self.async_next_scene(lights, parent, scenes)
        else:
            await self.async_turn_off_from_switch(lights, parent)

    async def async_wake_at_one(self, lights: list[str], scene: str, parent: Context | None = None) -> None:
        """Put lights into `scene` at 1% (raw brightness 2 on Philips Hue
        bulbs) in one command, whether they are off or already on."""
        if not lights:
            return
        now = dt_util.utcnow()
        prior = {light: self._dial_pct(light, self.hass.states.get(light), now)[1:] for light in lights}
        self.set_scene(lights, scene, leave_auto=True)
        await self.async_set_brightness(lights, brightness_pct=1, parent=parent, force_scene=True, wake_prior=prior)

    async def apply(self, scene: str, lights: list[str], transition: float, parent: Context | None = None) -> None:
        """Send Natural light's or the routine's current light to the lights,
        turning them on. Nightlight-labelled lights get Nightlight during
        Natural light's night and the routine's nightlight phase."""
        await self._send_each(self._wanted(lights, scene).items(), transition, parent)

    def _nightlights(self, scene: str) -> set[str]:
        """The lights Natural light or the routine gives Nightlight now: the
        Nightlight-labelled ones, in Natural light's night or the routine's
        nightlight phase."""
        night = self.target(scene).phase == ("night" if scene == NATURAL else "nightlight")
        return set(self.labelled("nightlight")) if night else set()

    # ---- Dimming -------------------------------------------------------------

    def _dial_pct(self, light: str, state: State | None, now: datetime) -> tuple[int, int, set[int]]:
        """The percentage step dimming works from for `light`, plus the
        burst's starting raw brightness and percentages already sent."""
        on = state is not None and state.state == STATE_ON
        raw = (state.attributes.get("brightness") or 0) if on else 0
        last = self._dial_level.get(light)
        if (
            last is not None
            and now - last[1] < QUICK_PRESS
            and (not on or raw == last[2] or (raw > 0 and any(abs(max(1, round(raw / 2.55)) - p) <= 2 for p in last[3])))
        ):
            return last[0], last[2], last[3]
        if not on:
            return 0, 0, set()
        return (max(1, round(raw / 2.55)) if raw else 0), raw, set()

    def _at_floor(self, light: str, state: State | None, now: datetime) -> bool:
        pct, start_raw, sent_pcts = self._dial_pct(light, state, now)
        if pct <= 0:
            return False
        if deep_dimming(self.hass, light):
            return pct <= 1 if sent_pcts else start_raw <= HUE_MIN_BRIGHTNESS
        return pct <= 10

    def at_floor(self, lights: list[str]) -> bool:
        """Whether every light in `lights` that's lit is at its dimming floor
        (1% / raw 2 on Hue bulbs, 10% on others)."""
        dimming = self.lit(lights)
        if not dimming:
            return False
        now = dt_util.utcnow()
        return all(self._at_floor(light, self.hass.states.get(light), now) for light in dimming)

    async def async_set_brightness(
        self,
        lights: list[str],
        brightness_pct: int | None = None,
        step_pct: int | None = None,
        parent: Context | None = None,
        *,
        force_scene: bool = False,
        wake_prior: Mapping[str, tuple[int, set[int]]] | None = None,
    ) -> None:
        """Dim or brighten lights, keeping them in their scenes, like Hue: a
        light in one goes on following it at that level (Natural light
        through the day, a colour scene as it drifts) until a scene is
        picked again. `step_pct` moves each light on from its own
        brightness (or its last commanded level within `QUICK_PRESS`),
        stopping Down at 1% (raw brightness 2) on Philips Hue bulbs and 10%
        on others. A light in a scene that's off comes on in it at that
        level; others just get the brightness. A light in its wake-up stops
        brightening there.

        The level is a share of the scene's usual brightness, so a light set
        while the scene is briefly dim isn't sent far brighter later: a light
        dimmed while the evening routine brightens is held at that level until
        it has, then follows it at that share of its full light; a Nightlight
        light at night takes a share of the light the scene gives the others.

        Every light is sent its command at once, so a slow bulb doesn't hold
        up the rest."""
        self.set_scene([light for light in lights if self.scenes.get(light) == WAKE_UP], "")
        for light in lights:
            self._turned_off.pop(light, None)
        # Worked out once for all the lights: the light each one's scene wants
        # for it now, before dimming (none for a light in no scene), the
        # Nightlight lights, and when the routine will have brightened (if
        # it's brightening).
        nightlights: dict[str, set[str]] = {}
        wanted = {
            entity_id: light for light, group in self._wanted(lights, nightlights=nightlights).items() for entity_id in group
        }
        ramp = self.routines.brightening_until() if any(self.scenes.get(light) == ROUTINE for light in wanted) else None
        ramp_full = self.evening_at(ramp).light.brightness_pct if ramp else 0
        brightness: dict[int, list[str]] = {}
        coming_on: dict[Light, list[str]] = {}
        kept = False
        now = dt_util.utcnow()
        for light in lights:
            state = self.hass.states.get(light)
            on = state is not None and state.state == STATE_ON
            floor = 1 if (step_pct is None or step_pct >= 0 or deep_dimming(self.hass, light)) else 10
            if brightness_pct is None:
                if step_pct is not None and step_pct < 0 and self._at_floor(light, state, now):
                    continue
                current_pct, start_raw, sent_pcts = self._dial_pct(light, state, now)
                base = current_pct + (step_pct or 0)
            else:
                base = round(brightness_pct)
            self._easing.pop(light, None)
            pct = min(max(base, floor), 100)
            if step_pct is not None and brightness_pct is None:
                self._dial_level[light] = (pct, now, start_raw, sent_pcts | {pct})
            elif wake_prior is not None:
                start_raw, sent_pcts = wake_prior.get(light, (0, set()))
                self._dial_level[light] = (pct, now, start_raw, sent_pcts | {pct})
            else:
                self._dial_level.pop(light, None)
            scene_light = wanted.get(light)
            if scene_light is not None:
                scene = self.scenes.get(light, "")
                if scene == ROUTINE and ramp is not None:
                    full = ramp_full
                    self._easing[light] = ramp
                elif light in nightlights.get(scene, ()):
                    full = self.target(scene).light.brightness_pct
                else:
                    full = scene_light.brightness_pct
                self.dimmed[light] = pct / full
                kept = True
            if scene_light is None or (on and not force_scene):
                brightness.setdefault(pct, []).append(light)
            else:
                coming_on.setdefault(replace(scene_light, brightness_pct=pct), []).append(light)
        # Only a level kept in a scene is saved.
        if kept:
            self.save()
        await asyncio.gather(
            *(self.sender.send(group, light, 0.4, parent) for light, group in coming_on.items()),
            *(
                self.sender.call("turn_on", group, parent=parent, brightness_pct=pct, transition=0.4)
                for pct, group in brightness.items()
            ),
        )

    def _wanted(
        self, lights: list[str], scene: str | None = None, nightlights: dict[str, set[str]] | None = None
    ) -> dict[Light, list[str]]:
        """The lights their scenes (or Natural light's or the routine's, as
        `scene`) want for them now, before dimming, each with its lights.
        Lights in none, or in wake up (which is fading them already), are
        left out. `nightlights` is filled in with the Nightlight lights it
        looks up, for a caller that needs them too."""
        groups: dict[Light, list[str]] = {}
        # Worked out once, for every light that needs them: the Nightlight
        # lights, and each colour scene's place for each of its colour bulbs.
        nightlights = {} if nightlights is None else nightlights
        places: dict[str, dict[str, int]] = {}
        for light in lights:
            current = scene or self.scenes.get(light, "")
            if current in PRESETS:
                wanted = PRESETS[current]
            elif palette := self.palettes.get(current):
                if not self.sender.has_colour(light):
                    wanted = palette.white
                else:
                    if current not in places:
                        in_current = set(lights) if scene else {b for b in lights if self.scenes.get(b) == current}
                        order = [b for b in sorted(set(self.in_scene(current)) | in_current) if self.sender.has_colour(b)]
                        places[current] = {bulb: i for i, bulb in enumerate(order)}
                    wanted = palette.colour(places[current].get(light, 0) + self._drift_step(palette))
            elif current == NATURAL or (current == ROUTINE and self.evening.phase in EVENING_PHASES):
                if current not in nightlights:
                    nightlights[current] = self._nightlights(current)
                wanted = PRESETS["nightlight"] if light in nightlights[current] else self.target(current).light
            else:
                continue
            groups.setdefault(wanted, []).append(light)
        return groups

    async def _send(self, lights: list[str], light: Light, transition: float, parent: Context | None = None) -> None:
        """Send `light` to lights in a scene, each at its own level."""
        by_level: dict[float, list[str]] = {}
        for entity_id in lights:
            by_level.setdefault(self.dimmed.get(entity_id, 1), []).append(entity_id)
        await asyncio.gather(
            *(self.sender.send(group, light.scaled(level), transition, parent) for level, group in by_level.items())
        )

    async def _send_each(
        self, groups: Iterable[tuple[Light, list[str]]], transition: float, parent: Context | None = None
    ) -> None:
        """Send each group of lights its light, all at once, so a slow bulb in
        one doesn't hold up the rest (or let an earlier command land after a
        later one)."""
        await asyncio.gather(*(self._send(group, light, transition, parent) for light, group in groups if group))

    # ---- Colour scenes -------------------------------------------------------

    async def async_preview(self, lights: list[str], palette: Palette, parent: Context | None = None) -> None:
        """Show colours being picked for a scene on these lights, spread
        across the colour bulbs as a colour scene's are (white bulbs get its
        white). The lights leave their scene and Auto, as if set by hand;
        how they were is kept, so cancelling puts them back (see
        async_end_preview)."""
        now = dt_util.utcnow()
        if now > self._preview_until:
            self._previewed = {}
        self._preview_until = now + PREVIEW_FOR
        was = {
            light: self._previewed.get(
                light,
                (self.scenes.get(light, ""), light in self.auto, self.dimmed.get(light), self.hass.states.get(light)),
            )
            for light in lights
        }
        self.set_scene(lights, "", leave_auto=True)
        self._previewed.update(was)
        order = sorted(light for light in lights if self.sender.has_colour(light))
        by_colour: dict[int, list[str]] = {}
        for i, light in enumerate(order):
            by_colour.setdefault(i % len(palette.colours), []).append(light)
        groups = [(palette.colour(index), group) for index, group in sorted(by_colour.items())]
        groups.append((palette.white, [light for light in lights if light not in order]))
        await self._send_each(groups, 0.4, parent)

    async def async_end_preview(self, lights: list[str], restore: bool, parent: Context | None = None) -> None:
        """The scene editor's closed. Saved, the lights are in the new scene
        and how they were is forgotten. Cancelled (`restore`), the lights it
        tried colours on go back to how they were: their scene (at its level)
        and Auto, or their own brightness and colour, or off. One put in a
        scene meanwhile is left as it is, and so is a scene that's gone, or a
        routine that's over."""
        before = {light: self._previewed.pop(light) for light in lights if light in self._previewed}
        if not restore or dt_util.utcnow() > self._preview_until:
            return
        back = {light: was for light, was in before.items() if light not in self.scenes and not self.excluded(light)}
        if not back:
            return
        for light, (scene, auto, level, _) in back.items():
            if scene in self.palettes or scene in PRESETS or scene == NATURAL or (
                scene == ROUTINE and self.evening.phase in EVENING_PHASES
            ):
                self.scenes[light] = scene
                if level is not None:
                    self.dimmed[light] = level
            if auto:
                self.auto.add(light)
        self._changed()
        off = [light for light, (*_, state) in back.items() if state is None or state.state != STATE_ON]
        # Lights put back off, in a scene, wait to be sent it when next switched on.
        self._stale.update(light for light in off if light in self.scenes)
        groups = self._wanted([light for light in back if light not in off])
        in_scene = {light for group in groups.values() for light in group}
        own = [light for light in back if light not in off and light not in in_scene]
        await asyncio.gather(
            self._send_each(groups.items(), 0.4, parent),
            *([self.sender.call("turn_off", off, parent=parent, transition=0.4)] if off else []),
            *(self.sender.call("turn_on", [light], parent=parent, transition=0.4, **_own_light(back[light][3])) for light in own),
        )

    @staticmethod
    def _drift_step(palette: Palette) -> int:
        return int(dt_util.utcnow().timestamp()) // (palette.drift_minutes * 60)

    @callback
    def _drift(self) -> None:
        """Every `drift_minutes` of each colour scene, start its bulbs that
        are on moving to their next colour, taking until the next move."""
        due = {}
        for scene, palette in self.palettes.items():
            step = self._drift_step(palette)
            if palette.drifts and self._drifted.get(scene) != step:
                self._drifted[scene] = step
                due[scene] = palette
        if not due:
            return
        # The colour bulbs that are on, by scene, in one look at the lights.
        lights: dict[str, list[str]] = {}
        for light in self.on(sorted(light for light, scene in self.scenes.items() if scene in due)):
            if self.sender.has_colour(light):
                lights.setdefault(self.scenes[light], []).append(light)
        for scene, on in lights.items():
            self.spawn(self.apply(scene, on, due[scene].drift_minutes * 60))

    # ---- Changes to the lights -----------------------------------------------

    @callback
    def _watch_lights(self) -> None:
        """Follow state changes of the lights in a scene or on Auto
        (re-subscribing only when that set of lights changes)."""
        watched = frozenset(self.scenes.keys() | self.auto)
        if watched == self._watched:
            return
        if self._unwatch:
            self._unwatch()
            self._unwatch = None
        self._watched = watched
        self._off_brightness = {k: v for k, v in self._off_brightness.items() if k in watched}
        if watched:
            self._unwatch = async_track_state_change_event(self.hass, sorted(watched), self._light_changed)

    @callback
    def _light_changed(self, event: Event[EventStateChangedData]) -> None:
        """A light in Natural light or the routine that's switched on picks
        up its scene's current light. One in another scene comes back on as
        it was, so it needs nothing, unless it was unreachable (a bulb
        switched off at the wall forgets its colour) or its scene has changed
        since. A light changed by someone else (from the dashboard, a light
        dialog, an automation) leaves its scene and Auto: one that's on and
        changed, or one switched on at a brightness of their own (the
        slider). Plain switching on or off by someone just takes a light off
        Auto (out of the routine or wake up holding it), keeping any other
        scene. Bulbs reporting their own state don't count (nor does one
        coming back after its power was cut), and nor does a bulb's follow-up
        report a moment after a command, which Home Assistant gives the
        command's context (so a switch-on from the dashboard reports again as
        if by its user). A wake-up light that's switched off is done with."""
        old, new = event.data["old_state"], event.data["new_state"]
        if old is None or new is None:
            return
        light, scene = new.entity_id, self.scenes.get(new.entity_id)
        ours = self.sender.is_ours(new.context)
        by_hand = bool(new.context.user_id or new.context.parent_id) and new.context.id != old.context.id and not ours
        if new.state == STATE_OFF:
            self._easing.pop(light, None)
            self._dial_level.pop(light, None)
            self._turned_off.pop(light, None)
            if old.state == STATE_ON and (brightness := old.attributes.get("brightness")) is not None:
                self._off_brightness[light] = brightness
            if scene == WAKE_UP:
                self.set_scene([light], "")
            if by_hand and old.state == STATE_ON:
                self.async_set_auto([light], False)
        if new.state != STATE_ON or ours:
            return
        if old.state != STATE_ON or by_hand:
            self._turned_off.pop(light, None)
        if by_hand and (old.state == STATE_ON or self._own_brightness(new)):
            self._dial_level.pop(light, None)
            self.set_scene([light], "", leave_auto=True)
        elif old.state != STATE_ON:
            if by_hand:
                self.async_set_auto([light], False)
                scene = self.scenes.get(light)
            stale = light in self._stale or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            self._stale.discard(light)
            if stale or scene in (NATURAL, ROUTINE):
                self.pick_up(light)

    @callback
    def pick_up(self, light: str) -> None:
        """Send a light that's come back on its scene's light. Lights coming
        back together (after a restart, a power cut) are picked up together."""
        first = not self._picking_up
        self._picking_up.add(light)
        if first:
            self.spawn(self._pick_up())

    async def _pick_up(self) -> None:
        """Send lights that have come back on their scenes' lights, a command
        for each light wanted rather than each bulb."""
        await asyncio.sleep(0)  # others coming back at the same moment join in
        lights, self._picking_up = sorted(self._picking_up), set()
        await self._send_each(self._wanted(lights).items(), 2)

    def _own_brightness(self, new: State) -> bool:
        """Whether a light was switched on at a brightness other than the one
        it was switched off at (as far as Hue-Lite knows)."""
        before = self._off_brightness.get(new.entity_id)
        brightness = new.attributes.get("brightness")
        return before is not None and brightness is not None and abs(brightness - before) > 2

    @callback
    def _scene_activated(self, event: Event[EventStateChangedData]) -> None:
        """One of Home Assistant's own scenes (scene editor, scenes.yaml) was
        activated. Like picking a scene in Hue, that takes its lights out of
        Hue-Lite's scenes and off Auto, so Natural light and the routines
        don't override it. Home Assistant records the activation before it
        sets the lights."""
        old, new = event.data["old_state"], event.data["new_state"]
        # Appearing, disappearing or coming back after a reload isn't an activation.
        if old is None or new is None or old.state == new.state or STATE_UNAVAILABLE in (old.state, new.state):
            return
        lights = new.attributes.get(ATTR_ENTITY_ID) or ()
        if isinstance(lights, str):
            lights = [lights]
        self.set_scene([light for light in lights if light.startswith(f"{LIGHT}.")], "", leave_auto=True)

    @callback
    def _entity_registry_updated(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """A light keeps its scene, Auto, dimmers and the scenes shown for it
        when its entity id changes, and Away and a late arrival still turn it
        off; one that's deleted, excluded or hidden is let go."""
        data = event.data
        light = data["entity_id"]
        if not light.startswith(f"{LIGHT}."):
            return
        if data["action"] == "remove":
            self.set_scene([light], "", leave_auto=True)
            self._stale.discard(light)
            self._off_brightness.pop(light, None)
            if self.routines.rename_light(light, None):
                self.save()
            self._rename_in_dimmers(light, None)
            self._rename_in_layouts(light, None)
        elif data["action"] == "update":
            if old := data.get("old_entity_id"):
                if old in self.scenes or old in self.auto:
                    if scene := self.scenes.pop(old, ""):
                        self.scenes[light] = scene
                    if (level := self.dimmed.pop(old, None)) is not None:
                        self.dimmed[light] = level
                    if old in self.auto:
                        self.auto.remove(old)
                        self.auto.add(light)
                    self._changed()
                for mapping in (self._easing, self._previewed, self._off_brightness, self._dial_level, self._turned_off):
                    if old in mapping:
                        mapping[light] = mapping.pop(old)
                if old in self._stale:
                    self._stale.remove(old)
                    self._stale.add(light)
                if self.routines.rename_light(old, light):
                    self.save()
                self._rename_in_dimmers(old, light)
                self._rename_in_layouts(old, light)
            if old or EXCLUDING_ENTITY_CHANGES.intersection(data["changes"]):
                self._release_excluded()

    @callback
    def _device_registry_updated(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        """A dimmer that's deleted is forgotten; a device's labels or area
        changing can exclude its lights."""
        data = event.data
        if data["action"] == "remove":
            device_id = data["device_id"]
            self._dial_target.pop(device_id, None)
            self._dial_down_at.pop(device_id, None)
            if device_id in self.dimmer_settings:
                self.set_dimmer(device_id, **dict.fromkeys(self.dimmer_settings[device_id]))
        if data["action"] != "update" or EXCLUDING_DEVICE_CHANGES.intersection(data["changes"]):
            self._release_excluded()

    @callback
    def _release_excluded(self, _event: Event | None = None) -> None:
        """Let go of lights that are now excluded (by their own, their
        device's or their area's label, or hidden)."""
        self.set_scene([light for light in self.scenes.keys() | self.auto if self.excluded(light)], "", leave_auto=True)

    # ---- Timelines -----------------------------------------------------------

    def _sun_times(self, today: date) -> SunTimes:
        if self._sun is None or self._sun[0] != today:
            fallback = SunTimes()

            def at(event: str) -> int:
                when = get_astral_event_date(self.hass, event, today)
                if when is None:
                    return getattr(fallback, event)
                when = dt_util.as_local(when)
                return when.hour * 60 + when.minute

            self._sun = (today, SunTimes(at("dawn"), at("sunrise"), at("noon"), at("sunset"), at("dusk")))
        return self._sun[1]

    def _evening_settings(self) -> EveningSettings:
        s = self.settings
        return EveningSettings(
            start_before_sunset=s["evening_start_before_sunset"],
            brighten=s["evening_brighten_minutes"],
            wind_down=s["evening_wind_down_minutes"],
            nightlight=s["evening_nightlight_minutes"],
            bedtime_weeknight=minutes(s["bedtime_weeknight"]),
            bedtime_weekend=minutes(s["bedtime_weekend"]),
        )

    def _targets(self, now: datetime) -> tuple[Target, Evening]:
        """Where Natural light and the evening routine are at `now`."""
        sun = self._sun_times(now.date())
        return (
            natural_light(now.hour * 60 + now.minute, sun),
            evening_routine(now, sun.sunset, self._evening_settings()),
        )

    @callback
    def _tick(self, _now: datetime) -> None:
        self._refresh()
        self._drift()
        self.routines.tick(dt_util.now())

    @callback
    def _refresh(self) -> None:
        """Work out where both timelines are now, move the lights that follow
        Natural light, and let the routine react to its timeline."""
        evening = self.evening
        self.natural, self.evening = self._targets(dt_util.now())
        # The sensors change as visibly as the lights do, not every minute.
        shown_natural, shown_evening = self._shown
        if self.natural.moved_from(shown_natural) or self.evening.moved_from(shown_evening):
            self._shown = (self.natural, self.evening)
            self._notify()
        self.follow(NATURAL)
        self.routines.evening_moved(evening)

    @callback
    def follow(self, scene: str) -> None:
        """Move a scene's lights that are on to its current light, once that
        has changed phase or moved noticeably since they were last moved. Slow
        blends then send a command every few minutes rather than every minute."""
        target, last = self.target(scene), self.followed.get(scene)
        if last is not None and not target.moved_from(last):
            return
        self.followed[scene] = target
        now = dt_util.utcnow()
        self._easing = {light: until for light, until in self._easing.items() if until > now}
        if lights := [light for light in self.on(self.in_scene(scene)) if light not in self._easing]:
            self.spawn(self.apply(scene, lights, 60))

    async def ease(self, lights: list[str], light: Light, until: datetime) -> None:
        """Fade lights from how they are to `light`, getting there at `until`;
        following their scene leaves them alone until then, unless they're
        switched off or dimmed."""
        for entity_id in lights:
            self._easing[entity_id] = until
        await self._send(lights, light, max((until - dt_util.utcnow()).total_seconds(), 2))

    def evening_at(self, when: datetime) -> Evening:
        """Where the evening routine will be at `when`."""
        return self._targets(dt_util.as_local(when))[1]
