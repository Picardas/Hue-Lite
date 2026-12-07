"""Hue Dimmer Switches (RWL02x) and SONOFF ZBMINIR2 wall switches (paired with
ZHA): each controls the lights in its area, or the ones chosen for it on the
dashboard. On a Hue dimmer: On steps through its scenes, Off turns them off,
and Up/Down dim while keeping the scene. On a ZBMINIR2 wall switch (in detached
relay mode): flipping toggles on/off, while quick flips within QUICK_PRESS step
through its scenes."""

from typing import TYPE_CHECKING

from homeassistant.core import CALLBACK_TYPE, Context, Event, callback
from homeassistant.helpers import device_registry as dr

from .const import DIMMER_COMMANDS, DIMMER_MODEL_PREFIX, SWITCH_COMMANDS, SWITCH_MODEL

if TYPE_CHECKING:
    from .engine import HueLite


@callback
def async_listen(lite: HueLite) -> CALLBACK_TYPE:
    @callback
    def pressed(event: Event) -> None:
        command = event.data.get("command")
        if command not in DIMMER_COMMANDS and command not in SWITCH_COMMANDS:
            return
        device = dr.async_get(lite.hass).async_get(event.data.get("device_id") or "")
        if device is None or (kind := dimmer_kind(device)) is None:
            return
        allowed = DIMMER_COMMANDS if kind == "dimmer" else SWITCH_COMMANDS
        if command not in allowed:
            return
        button = command.split("_")[0] if kind == "dimmer" else command
        if lights := lite.dimmer_lights(device):
            lite.spawn(_press(lite, button, lights, event.context, lite.dimmer_cycle(device.id, lights)))

    return lite.hass.bus.async_listen("zha_event", pressed)


def dimmer_kind(device: dr.AnyDeviceEntry) -> str | None:
    """The kind of switch (`dimmer` or `switch`), or None if it isn't one."""
    # A child device (one part of a product) has no model of its own.
    if not isinstance(device, dr.DeviceEntry):
        return None
    model = device.model or ""
    if model.startswith(DIMMER_MODEL_PREFIX):
        return "dimmer"
    if model == SWITCH_MODEL:
        return "switch"
    return None


def is_dimmer(device: dr.AnyDeviceEntry) -> bool:
    return dimmer_kind(device) is not None


async def _press(lite: HueLite, button: str, lights: list[str], parent: Context, cycle: list[str]) -> None:
    if button == "toggle":
        await lite.async_toggle_scene(lights, parent, cycle)
    elif button == "on":
        await lite.async_next_scene(lights, parent, cycle)
    elif button == "off":
        await lite.async_turn_off_from_switch(lights, parent)
    else:
        up = button == "up"
        if dimming := lite.on(lights):
            await lite.async_set_brightness(dimming, step_pct=10 if up else -10, parent=parent)
