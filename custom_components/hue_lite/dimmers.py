"""Hue Dimmer Switches (RWL02x), SONOFF ZBMINIR2 wall switches and Philips Hue
Tap Dial Switches (RDM002, paired with ZHA): each controls the lights in its
area, or the ones chosen for it on the dashboard."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import CALLBACK_TYPE, Context, Event, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from .const import (
    DIAL_PAUSE,
    DIMMER_COMMANDS,
    DIMMER_MODEL_PREFIX,
    SWITCH_COMMANDS,
    SWITCH_MODEL,
    TAP_DIAL_BUTTONS,
    TAP_DIAL_MODEL,
    TAP_DIAL_ROTATE,
)

if TYPE_CHECKING:
    from .engine import HueLite

_KIND_COMMANDS = {
    "dimmer": DIMMER_COMMANDS,
    "switch": SWITCH_COMMANDS,
    "tap_dial": TAP_DIAL_BUTTONS | {TAP_DIAL_ROTATE},
}
_ALL_COMMANDS = DIMMER_COMMANDS | SWITCH_COMMANDS | TAP_DIAL_BUTTONS | {TAP_DIAL_ROTATE}

PRESS_BUTTONS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "dimmer": frozenset({"on", "off", "up", "down"}),
        "switch": frozenset({"toggle", "on", "off"}),
        "tap_dial": frozenset({"1", "2", "3", "4", "dial_up", "dial_down"}),
    }
)


@callback
def _is_command(data: Mapping[str, Any]) -> bool:
    return data.get("command") in _ALL_COMMANDS


@callback
def async_listen(lite: HueLite) -> CALLBACK_TYPE:
    @callback
    def pressed(event: Event) -> None:
        command = event.data.get("command")
        device = dr.async_get(lite.hass).async_get(event.data.get("device_id") or "")
        if device is None or (kind := dimmer_kind(device)) is None or command not in _KIND_COMMANDS[kind]:
            return
        if kind == "tap_dial":
            if command == TAP_DIAL_ROTATE:
                if step := _dial_step(event.data):
                    lite.spawn(_tap_rotate(lite, device, *step, event.context))
            else:
                lite.spawn(async_press(lite, device, command.split("_")[1], event.context))
            return
        button = command.split("_")[0] if kind == "dimmer" else command
        lite.spawn(async_press(lite, device, button, event.context))

    return lite.hass.bus.async_listen("zha_event", pressed, event_filter=_is_command)


def dimmer_kind(device: dr.AnyDeviceEntry) -> str | None:
    """The kind of switch (`dimmer`, `switch` or `tap_dial`), or None if it isn't one."""
    # A child device (one part of a product) has no model of its own.
    if not isinstance(device, dr.DeviceEntry):
        return None
    model = device.model or ""
    if model.startswith(DIMMER_MODEL_PREFIX):
        return "dimmer"
    if model == SWITCH_MODEL:
        return "switch"
    if model == TAP_DIAL_MODEL:
        return "tap_dial"
    return None


def _dial_step(data: Mapping[str, Any]) -> tuple[bool, int] | None:
    """Direction (`up`) and step percentage [5..30] from a Tap Dial `step_with_on_off` event."""
    params = data.get("params")
    if not isinstance(params, Mapping):
        return None
    mode, size = params.get("step_mode"), params.get("step_size")
    raw_mode = getattr(mode, "value", mode)
    if isinstance(raw_mode, bool):
        return None
    if raw_mode in (0, "0", "Up", "StepMode.Up"):
        up = True
    elif raw_mode in (1, "1", "Down", "StepMode.Down"):
        up = False
    else:
        return None
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0 or size > 255:
        return None
    return up, max(5, min(30, round(size / 2.55)))


async def async_press(lite: HueLite, device: dr.DeviceEntry, button: str, parent: Context) -> None:
    """Run a dimmer, wall switch or Tap Dial button (or dial step)."""
    if (kind := dimmer_kind(device)) is None or button not in PRESS_BUTTONS[kind]:
        return
    if kind == "tap_dial":
        if button in ("dial_up", "dial_down"):
            await _tap_rotate(lite, device, button == "dial_up", 15, parent)
        else:
            await _tap_button(lite, device, button, parent)
    elif lights := lite.dimmer_lights(device):
        await _press(lite, button, lights, parent, lite.dimmer_cycle(device.id, lights))


async def _press(lite: HueLite, button: str, lights: list[str], parent: Context, cycle: list[str]) -> None:
    if button == "toggle":
        await lite.async_toggle_scene(lights, parent, cycle)
    elif button == "on":
        await lite.async_next_scene(lights, parent, cycle)
    elif button == "off":
        await lite.async_turn_off_from_switch(lights, parent)
    else:
        up = button == "up"
        if dimming := lite.lit(lights):
            await lite.async_set_brightness(dimming, step_pct=10 if up else -10, parent=parent)


async def _tap_button(lite: HueLite, device: dr.DeviceEntry, button: str, parent: Context) -> None:
    lite._dial_down_at.pop(device.id, None)
    settings = lite.dimmer_settings.get(device.id, {})
    quick_off = settings.get("quick_off", True)
    if button == "1":
        lite._dial_target[device.id] = "room"
        if lights := lite.dimmer_lights(device):
            await lite.async_toggle_scene(lights, parent, lite.dimmer_cycle(device.id, lights), quick_off=quick_off)
    elif button == "2":
        lite._dial_target[device.id] = "spot"
        if lights := lite.spot_lights(device):
            await lite.async_toggle_scene(lights, parent, lite.spot_cycle(device.id, lights), quick_off=quick_off)
    elif button == "3":
        lite._dial_target.pop(device.id, None)
        room, spot = lite.dimmer_lights(device), lite.spot_lights(device)
        if lights := list(dict.fromkeys([*room, *spot])):
            await lite.async_turn_off_from_switch(lights, parent)
    elif button == "4":
        whole = settings.get("button_4") == "whole_home"
        if whole:
            lite._dial_target.pop(device.id, None)
        lights = lite.lights() if whole else lite.other_room_lights(device)
        await lite.async_turn_off_from_switch(lights, parent)


async def _tap_rotate(lite: HueLite, device: dr.DeviceEntry, up: bool, step_pct: int, parent: Context) -> None:
    target = lite._dial_target.get(device.id, "room")
    lights = lite.spot_lights(device) if target == "spot" else []
    if not lights:
        target = "room"
        lights = lite.dimmer_lights(device)
    if not lights:
        return
    cycle = lite.spot_cycle(device.id, lights) if target == "spot" else lite.dimmer_cycle(device.id, lights)
    spot_first = next(iter(lite.spot_cycle(device.id, lights) or cycle), None)
    if up:
        lite._dial_down_at.pop(device.id, None)
    if dimming := lite.lit(lights):
        if not up:
            now = dt_util.utcnow()
            last_down = lite._dial_down_at.get(device.id)
            lite._dial_down_at[device.id] = now
            if spot_first and lite.at_floor(dimming):
                if (last_down is None or now - last_down >= DIAL_PAUSE) and lite.current_scene(dimming) != spot_first:
                    await lite.async_wake_at_one(dimming, spot_first, parent)
                return
        await lite.async_set_brightness(dimming, step_pct=step_pct if up else -step_pct, parent=parent)
    elif up and (wake_scene := spot_first if target == "spot" else next(iter(cycle), None)):
        await lite.async_wake_at_one(lights, wake_scene, parent)
