"""The Lights dashboard: serves its script (a dashboard strategy and its cards)
to every page, and over the websocket tells it how Hue-Lite is set up and
keeps the settings every dashboard shares (each room's and light's scenes,
each dimmer's lights and scenes, and your own scenes), sending them to the
dashboards open as they change. The scene editor saves, deletes and tries
out your own scenes through it too."""

from collections.abc import Callable
import functools
import hashlib
import math
from pathlib import Path
from typing import Any

import probatio as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import color as color_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, SIGNAL_SHARED
from .dimmers import PRESS_BUTTONS, async_press, dimmer_kind
from .engine import HueLite, async_get_loaded
from .lights import light_rgb, rgb_color
from .shared import BUILTIN_NAMES, MAX_CUSTOM, MAX_LAYOUTS, TILE_SCENES, custom_scene, scene_set
from .targets import LIGHT, light_area, may_control
from .timeline import GAMUT_C, PALETTES, PRESETS, kelvin_for, palette_from_stored

# Hue-Lite's own websocket error codes (Home Assistant's are in websocket_api).
ERR_NOT_LOADED = "not_loaded"
ERR_UNKNOWN_SCENE = "unknown_scene"
ERR_TOO_MANY = "too_many"
ERR_INVALID = "invalid"
ERR_NAME_TAKEN = "name_taken"
ERR_NO_SCENES = "no_scenes"

FRONTEND = Path(__file__).parent / "frontend"
SCRIPT = FRONTEND / "hue-lite.js"
URL = f"/{DOMAIN}/hue-lite.js"
# What every page loads: it loads the script, trying again if it doesn't arrive.
LOADER = FRONTEND / "hue-lite-loader.js"
LOADER_URL = f"/{DOMAIN}/hue-lite-loader.js"
DATA_URL: HassKey[str] = HassKey(f"{DOMAIN}_dashboard_url")

# Each preset's and colour scene's colours as a colour bulb reports them (for
# their tiles), with their brightness and a colour scene's pace (for a copy
# made in the scene editor).
SCENE_COLOURS = {
    **{
        preset: {"rgb_colors": [light_rgb(light)], "brightness": [round(light.brightness_pct)]}
        for preset, light in PRESETS.items()
    },
    **{
        scene: {
            "rgb_colors": [rgb_color((x, y)) for x, y, _ in palette.colours],
            "brightness": [round(b) for _, _, b in palette.colours],
            "drift_minutes": palette.drift_minutes,
        }
        for scene, palette in PALETTES.items()
    },
}


async def async_register(hass: HomeAssistant) -> None:
    """Serve the script and its loader (versioned by their content, so
    browsers pick up a new one) and register the websocket commands. Once per
    run."""
    content = b"".join([await hass.async_add_executor_job(path.read_bytes) for path in (LOADER, SCRIPT)])
    hass.data[DATA_URL] = f"{LOADER_URL}?v={hashlib.sha256(content).hexdigest()[:8]}"
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(URL, str(SCRIPT), cache_headers=True),
            StaticPathConfig(LOADER_URL, str(LOADER), cache_headers=True),
        ]
    )
    for command in (
        websocket_config,
        websocket_claim_dashboard,
        websocket_subscribe,
        websocket_set_scenes,
        websocket_set_dimmer,
        websocket_press,
        websocket_save_scene,
        websocket_preview_scene,
        websocket_end_preview,
        websocket_delete_scene,
    ):
        websocket_api.async_register_command(hass, command)


@callback
def async_add_script(hass: HomeAssistant) -> Callable[[], None]:
    """Load the script (through its loader) on every frontend page while
    Hue-Lite is set up."""
    url = hass.data[DATA_URL]
    add_extra_js_url(hass, url)
    return lambda: remove_extra_js_url(hass, url)


type Handler = Callable[[HomeAssistant, websocket_api.ActiveConnection, dict[str, Any], HueLite], None]


def _with_hue_lite(handler: Handler) -> websocket_api.WebSocketCommandHandler:
    """A command for the running Hue-Lite, which it's handed; while Hue-Lite
    isn't set up, the answer is an error."""

    @callback
    @functools.wraps(handler)
    def command(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        if (hue_lite := async_get_loaded(hass)) is None:
            connection.send_error(msg["id"], ERR_NOT_LOADED, "Hue-Lite isn't set up")
        else:
            handler(hass, connection, msg, hue_lite)

    return command


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/config"})
@_with_hue_lite
def websocket_config(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    connection.send_result(msg["id"], _config(hue_lite))


_DIMMER_NAMES = {"dimmer": "Hue dimmer", "switch": "Wall switch", "tap_dial": "Tap dial"}
_TAP_DIAL_FIELDS = ("spot", "spot_scenes", "quick_off", "button_4")


@callback
def _config(hue_lite: HueLite) -> dict[str, Any]:
    """What the dashboard needs: the role labels, the labels it can show
    (role labels and labels on lights, their devices and areas; Home Assistant
    only lists every label to admins), Hue-Lite's entity ids, the lights that
    take part and their areas, and the scenes' colours."""
    hass = hue_lite.hass
    entities, devices, areas = er.async_get(hass), dr.async_get(hass), ar.async_get(hass)
    wanted = set(hue_lite.labels.values())
    lights = hue_lite.lights(reachable=False)
    light_areas: dict[str, str | None] = {}
    for entity_id in lights:
        entry = entities.async_get(entity_id)
        device = devices.async_get(entry.device_id) if entry and entry.device_id else None
        area_id = light_area(hass, entry, device) if entry else None
        light_areas[entity_id] = area_id
        if entry:
            wanted |= entry.labels
        if device:
            wanted |= device.labels
        if area_id and (area := areas.async_get_area(area_id)):
            wanted |= area.labels
    return {
        "roles": hue_lite.labels,
        "labels": [
            {"label_id": label.label_id, "name": label.name, "icon": label.icon}
            for label in lr.async_get(hass).async_list_labels()
            if label.label_id in wanted
        ],
        "entities": hue_lite.entity_ids,
        # The lights that take part, for the dashboard to show, and the area
        # each is in (a child device's can come from its parent).
        "lights": lights,
        "areas": light_areas,
        "presets": SCENE_COLOURS,
        "dimmers": [
            {
                "id": device.id,
                "kind": kind,
                "name": device.name_by_user or device.name or _DIMMER_NAMES[kind],
                "area_id": device.area_id,
            }
            for device in devices.devices
            if device.disabled_by is None and (kind := dimmer_kind(device)) is not None
        ]
        if hue_lite.use_dimmers
        else [],
        # Whether an admin's browser should add the Lights dashboard (see
        # websocket_claim_dashboard).
        "add_dashboard": hue_lite.use_dashboard and not hue_lite.dashboard_added,
    }


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/claim_dashboard", vol.Optional("release", default=False): bool}
)
@websocket_api.require_admin
@_with_hue_lite
def websocket_claim_dashboard(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite
) -> None:
    """The Lights dashboard is added by an admin's browser, with Home
    Assistant's own dashboard commands. The first to claim it adds it (or
    finds one already there); `release` gives the claim back if that failed."""
    connection.send_result(msg["id"], {"claimed": hue_lite.claim_dashboard(msg["release"])})


# Scene ids: the built-in ones or your own (checked when the command's
# handled: see _known).
SCENE_IDS = vol.All(cv.ensure_list, [vol.All(str, vol.Length(1, 64))], vol.Length(max=len(TILE_SCENES) + MAX_CUSTOM))
SCENE_SET = vol.Any(
    None,
    {vol.Required("order"): SCENE_IDS, vol.Required("hidden"): SCENE_IDS, vol.Optional("more"): SCENE_IDS},
)


def _known(hue_lite: HueLite, scenes: dict[str, list[str]] | None) -> bool:
    """Whether a set of scenes ({order, hidden, more}) names only scenes there are."""
    tiles = hue_lite.tile_scenes()
    return scenes is None or all(s in tiles for s in (*scenes["order"], *scenes["hidden"], *scenes.get("more", ())))


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/subscribe"})
@_with_hue_lite
def websocket_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite
) -> None:
    """The shared settings, now and whenever they change (from any dashboard,
    and after Hue-Lite reloads)."""

    @callback
    def send(payload: dict[str, Any] | None = None) -> None:
        if payload is not None:
            connection.send_message(websocket_api.event_message(msg["id"], payload))
        elif current := async_get_loaded(hass):
            connection.send_message(websocket_api.event_message(msg["id"], current.shared()))

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(hass, SIGNAL_SHARED, send)
    connection.send_result(msg["id"])
    send(hue_lite.shared())


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/set_scenes", vol.Required("key"): vol.All(str, vol.Length(1, 255)), vol.Required("scenes"): SCENE_SET}
)
@_with_hue_lite
def websocket_set_scenes(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    """Set a room's or light's scenes for every dashboard, or with None put
    them back to the default. Anyone who may control a light can: it's only
    which scenes show (a read-only user can't)."""
    if not _may_edit_shared(connection, hue_lite):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "You can't control any lights")
        return
    if not _known(hue_lite, msg["scenes"]):
        connection.send_error(msg["id"], ERR_UNKNOWN_SCENE, "There's no such scene")
        return
    if msg["scenes"] is not None and msg["key"] not in hue_lite.layouts and len(hue_lite.layouts) >= MAX_LAYOUTS:
        connection.send_error(msg["id"], ERR_TOO_MANY, "Too many rooms and lights with their own scenes")
        return
    hue_lite.set_layout(msg["key"], scene_set(msg["scenes"], hue_lite.tile_scenes()))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_dimmer",
        vol.Required("device_id"): str,
        vol.Optional("lights"): vol.Any(None, vol.All(cv.entity_ids, vol.Length(max=100))),
        vol.Optional("scenes"): SCENE_SET,
        vol.Optional("spot"): vol.Any(None, vol.All(cv.entity_ids, vol.Length(max=100))),
        vol.Optional("spot_scenes"): SCENE_SET,
        vol.Optional("quick_off"): bool,
        vol.Optional("button_4"): vol.In(("other_rooms", "whole_home")),
    }
)
@websocket_api.require_admin
@_with_hue_lite
def websocket_set_dimmer(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    """Choose the lights and scenes a dimmer, wall switch or Tap Dial controls
    (Admins only: a switch controls lights for whoever presses it)."""
    device = dr.async_get(hass).async_get(msg["device_id"])
    if device is None or (kind := dimmer_kind(device)) is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "That isn't a Hue dimmer, Tap Dial or wall switch")
        return
    if kind != "tap_dial" and any(key in msg for key in _TAP_DIAL_FIELDS):
        connection.send_error(msg["id"], ERR_INVALID, "Only a Tap Dial has those settings")
        return
    if not _known(hue_lite, msg.get("scenes")) or not _known(hue_lite, msg.get("spot_scenes")):
        connection.send_error(msg["id"], ERR_UNKNOWN_SCENE, "There's no such scene")
        return
    changes = {key: msg[key] for key in ("lights", "scenes", *_TAP_DIAL_FIELDS) if key in msg}
    for key in ("scenes", "spot_scenes"):
        if changes.get(key):
            changes[key] = scenes = scene_set(changes[key], hue_lite.tile_scenes(), more=False)
            if not set(scenes["order"]) - set(scenes["hidden"]):
                connection.send_error(msg["id"], ERR_NO_SCENES, "A switch needs at least one scene to step through")
                return
    for key in ("lights", "spot"):
        if key in changes:
            changes[key] = [light for light in (changes[key] or ()) if light.startswith(f"{LIGHT}.")] or None
    hue_lite.set_dimmer(device.id, **changes)
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/press", vol.Required("device_id"): str, vol.Required("button"): str}
)
@websocket_api.require_admin
@_with_hue_lite
def websocket_press(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite
) -> None:
    """Run a dimmer, wall switch or Tap Dial button (or dial step) from the dashboard."""
    if not hue_lite.use_dimmers:
        connection.send_error(msg["id"], ERR_INVALID, "Dimmers and switches are turned off")
        return
    device = dr.async_get(hass).async_get(msg["device_id"])
    if (
        not isinstance(device, dr.DeviceEntry)
        or device.disabled_by is not None
        or (kind := dimmer_kind(device)) is None
    ):
        connection.send_error(msg["id"], ERR_INVALID, "That isn't an active Hue dimmer, Tap Dial or wall switch")
        return
    if msg["button"] not in PRESS_BUTTONS[kind]:
        connection.send_error(msg["id"], ERR_INVALID, "That switch doesn't have that button")
        return
    hue_lite.spawn(async_press(hue_lite, device, msg["button"], connection.context(msg)))
    connection.send_result(msg["id"])


# The colours a Hue colour bulb can show (gamut C); picked colours outside it
# are brought inside.
HUE_GAMUT = color_util.GamutType(*(color_util.XYPoint(*pt) for pt in GAMUT_C))
_BUILTIN_XY = {
    **{tuple(rgb_color((x, y))): (x, y) for palette in PALETTES.values() for x, y, _ in palette.colours},
    **{tuple(light_rgb(light)): light.xy_color for light in PRESETS.values()},
}


def _xy(value: Any) -> tuple[float, float]:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1
            for v in value
        )
    ):
        raise vol.Invalid("xy must be two numbers between 0 and 1")
    pt = (float(value[0]), float(value[1]))
    if not color_util.check_point_in_lamps_reach(pt, HUE_GAMUT):
        pt = color_util.get_closest_point_to_point(pt, HUE_GAMUT)
    return (round(pt[0], 4), round(pt[1], 4))


PERCENT = vol.All(int, vol.Range(1, 100))
# A scene's colours as the editor sends them: RGB (and optional exact xy) with
# a brightness each, plus optional white colour temperature.
COLOURS = {
    vol.Optional("kelvin"): vol.All(int, vol.Range(2000, 6500)),
    vol.Required("colours"): vol.All(
        [
            {
                vol.Required("rgb"): vol.All([vol.All(int, vol.Range(0, 255))], vol.Length(3, 3)),
                vol.Optional("xy"): _xy,
                vol.Required("brightness"): PERCENT,
            }
        ],
        vol.Length(1, 8),
    ),
}


def _colours(msg: dict[str, Any], before: list[list[float]] | None = None) -> dict[str, list]:
    """The editor's colours as stored: each as [x, y, brightness] inside Hue's
    gamut, and `white` as [brightness, kelvin] (the first colour's nearest
    white, or `msg["kelvin"]` when given, at the colours' average brightness).
    When `kelvin` is given (picking white warmth in a room dialog), `colours`
    uses its matching `xy` so `xy`-only colour strips follow it too. Changing a
    scene (`before`: its stored colours) or copying a built-in keeps its exact
    xy colour so saving doesn't shift colours through 8-bit RGB."""
    if (kelvin := msg.get("kelvin")) is not None:
        xy = tuple(round(v, 4) for v in color_util.color_hs_to_xy(*color_util.color_temperature_to_hs(kelvin)))
        colours = [[*xy, c["brightness"]] for c in msg["colours"]]
    else:
        known = {**_BUILTIN_XY, **{tuple(rgb_color((x, y))): (x, y) for x, y, _ in before or ()}}
        colours = [
            [
                *(
                    c.get("xy")
                    or known.get(tuple(c["rgb"]))
                    or (round(v, 4) for v in color_util.color_RGB_to_xy(*c["rgb"], HUE_GAMUT))
                ),
                c["brightness"],
            ]
            for c in msg["colours"]
        ]
    avg = round(sum(c["brightness"] for c in msg["colours"]) / len(colours))
    return {"colours": colours, "white": [avg, kelvin or kelvin_for(tuple(colours[0][:2]))]}


def _may_edit_shared(connection: websocket_api.ActiveConnection, hue_lite: HueLite) -> bool:
    """Whether the user may change what every dashboard shares: they may
    control some light (a read-only user can't)."""
    user = connection.user
    return user.is_admin or any(user.permissions.check_entity(light, POLICY_CONTROL) for light in hue_lite.hass.states.async_entity_ids(LIGHT))


def _on_a_dimmer(hue_lite: HueLite, scene_id: str) -> bool:
    """Whether some Hue dimmer's or Tap Dial's cycle steps through one of
    your own scenes (it's in its scenes or spot scenes, and not hidden there)."""
    return any(
        scene_id in scenes["order"] and scene_id not in scenes["hidden"]
        for settings in hue_lite.dimmer_settings.values()
        for key in ("scenes", "spot_scenes")
        if (scenes := settings.get(key))
    )


def _why_not_change(connection: websocket_api.ActiveConnection, hue_lite: HueLite, scene_id: str) -> str | None:
    """Why the user may not change or delete one of your own scenes, or None
    if they may: they must be able to control lights at all, and every light
    in it; and only an admin may change one a dimmer steps through (a dimmer
    controls lights for whoever presses it, so only admins set dimmers)."""
    if not _may_edit_shared(connection, hue_lite):
        return "You can't control any lights"
    if not connection.user.is_admin and _on_a_dimmer(hue_lite, scene_id):
        return "Only an admin can change a scene a dimmer steps through"
    if not may_control(hue_lite.hass, connection.user, hue_lite.in_scene(scene_id)):
        return "That scene is on lights you can't control"
    return None


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/save_scene",
        vol.Optional("scene"): vol.All(str, vol.Length(1, 64)),
        vol.Required("name"): vol.All(str, vol.Length(1, 30)),
        vol.Required("icon"): vol.All(str, vol.Length(max=64)),
        **COLOURS,
        vol.Optional("drift_minutes", default=3): vol.All(int, vol.Range(1, 60)),
        vol.Optional("show"): {
            vol.Optional("layouts", default=list): vol.All([vol.All(str, vol.Length(1, 255))], vol.Length(max=100)),
            vol.Optional("dimmers", default=list): vol.All([str], vol.Length(max=20)),
            vol.Optional("spot_dimmers", default=list): vol.All([str], vol.Length(max=20)),
        },
    }
)
@_with_hue_lite
def websocket_save_scene(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    """Add one of your own scenes (no `scene`) or change one (`scene`: its
    id). Its colours come as RGB with a brightness each (one colour: static),
    and white bulbs get `white` (by default: the first colour's nearest white,
    at the colours' average brightness). A new one is shown where `show` says
    (the room, lights and dimmers it was made for).

    Anyone who may control a light can add one, and change one unless it's on
    lights they may not control or a dimmer steps through it (then only an
    admin can). Only an admin's new scene joins a dimmer's, as only admins
    set dimmers. Two of your own scenes can't share a name, as actions can
    name them."""
    scene_id = msg.get("scene")
    if scene_id is not None and scene_id not in hue_lite.custom:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "That isn't one of your scenes")
        return
    if scene_id is not None and (why := _why_not_change(connection, hue_lite, scene_id)):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, why)
        return
    if scene_id is None and not _may_edit_shared(connection, hue_lite):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "You can't control any lights")
        return
    if scene_id is None and len(hue_lite.custom) >= MAX_CUSTOM:
        connection.send_error(msg["id"], ERR_TOO_MANY, "Too many scenes of your own")
        return
    before = hue_lite.custom[scene_id]["colours"] if scene_id is not None else None
    scene = custom_scene({"name": msg["name"], "icon": msg["icon"], **_colours(msg, before), "drift_minutes": msg["drift_minutes"]})
    if scene is None:
        connection.send_error(msg["id"], ERR_INVALID, "That isn't a scene")
        return
    name = scene["name"].casefold()
    renamed = scene_id is None or hue_lite.custom[scene_id]["name"].casefold() != name
    if (renamed and name in BUILTIN_NAMES) or any(
        other["name"].casefold() == name for other_id, other in hue_lite.custom.items() if other_id != scene_id
    ):
        connection.send_error(msg["id"], ERR_NAME_TAKEN, "There's a scene called that already")
        return
    resolved_show: dict[str, list[str]] | None = None
    if scene_id is None and (show := msg.get("show")):
        devices = dr.async_get(hass)
        keys = list(dict.fromkeys(show.get("layouts", [])))
        # New rooms and lights only while there's room for them.
        new = [k for k in keys if k not in hue_lite.layouts][: max(MAX_LAYOUTS - len(hue_lite.layouts), 0)]
        resolved_show = {
            "layouts": [k for k in keys if k in hue_lite.layouts or k in new],
            "dimmers": [
                d
                for d in show.get("dimmers", [])
                if connection.user.is_admin
                and (device := devices.async_get(d))
                and device.disabled_by is None
                and dimmer_kind(device) is not None
            ],
            "spot_dimmers": [
                d
                for d in show.get("spot_dimmers", [])
                if connection.user.is_admin
                and (device := devices.async_get(d))
                and device.disabled_by is None
                and dimmer_kind(device) == "tap_dial"
            ],
        }
    connection.send_result(msg["id"], {"id": hue_lite.save_custom_scene(scene_id, scene, resolved_show)})


# The most lights colours are tried on at once (Whole home in a big house).
MAX_PREVIEW = 500


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/preview_scene",
        vol.Required("lights"): vol.All(cv.entity_ids, vol.Length(1, MAX_PREVIEW)),
        **COLOURS,
    }
)
@_with_hue_lite
def websocket_preview_scene(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    """Show colours being picked in the scene editor on the lights it was
    opened for, as a colour scene spreads them. The lights leave their scene,
    as if set by hand. Only lights the user may control (as with the
    actions), and not excluded ones (which the dashboard doesn't show)."""
    lights = [
        light
        for light in hue_lite.lights({ATTR_ENTITY_ID: msg["lights"]})
        if not hue_lite.excluded(light) and may_control(hass, connection.user, [light])
    ]
    palette = palette_from_stored({**_colours(msg), "drift_minutes": 3}, as_temperature="kelvin" in msg)
    hue_lite.spawn(hue_lite.async_preview(lights, palette, connection.context(msg)))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/end_preview",
        vol.Required("lights"): vol.All(cv.entity_ids, vol.Length(1, MAX_PREVIEW)),
        vol.Required("restore"): bool,
    }
)
@_with_hue_lite
def websocket_end_preview(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    """The scene editor closed after trying colours on these lights: saved,
    or cancelled (`restore`), when they go back to how they were. Only
    lights the user may control, as with trying colours."""
    lights = [light for light in msg["lights"] if may_control(hass, connection.user, [light])]
    hue_lite.spawn(hue_lite.async_end_preview(lights, msg["restore"], connection.context(msg)))
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/delete_scene", vol.Required("scene"): vol.All(str, vol.Length(1, 64))})
@_with_hue_lite
def websocket_delete_scene(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], hue_lite: HueLite) -> None:
    """Delete one of your own scenes (the built-in ones can't be). Whoever
    may change it can (deleting it takes its lights out of it, and its
    dimmers stop stepping through it)."""
    if msg["scene"] not in hue_lite.custom:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "That isn't one of your scenes")
        return
    if why := _why_not_change(connection, hue_lite, msg["scene"]):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, why)
        return
    hue_lite.delete_custom_scene(msg["scene"])
    connection.send_result(msg["id"])
