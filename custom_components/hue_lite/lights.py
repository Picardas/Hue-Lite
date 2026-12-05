"""Talking to the bulbs: sending them their light through Home Assistant's
light actions, called as Hue-Lite (a context of its own, so its changes
aren't taken for someone else's) and without commands piling up behind a slow
bulb; and the colours they report, for the dashboard."""

import asyncio
import logging
from typing import Any

import probatio as vol

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.color import color_hs_to_RGB, color_temperature_to_hs, color_xy_to_RGB

from .const import HUE_MIN_BRIGHTNESS
from .targets import LIGHT, deep_dimming, wide_gamut
from .timeline import Light

_LOGGER = logging.getLogger(__name__)

COLOUR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
_BRIGHTNESS_KEYS = ("brightness", "brightness_pct")
_COLOUR_KEYS = ("xy_color", "color_temp_kelvin", "hs_color", "rgb_color")

# A light action: its service, data, and what caused it.
type Command = tuple[str, dict[str, Any], Context | None]


def _merge(old: Command, new: Command) -> Command:
    """Combine a queued `turn_on` with a newer `turn_on` so a brightness step
    doesn't drop a waiting colour or scene. `turn_off` always replaces."""
    if old[0] != "turn_on" or new[0] != "turn_on":
        return new
    data = dict(old[1])
    new_data = new[1]
    if any(k in new_data for k in _BRIGHTNESS_KEYS):
        for k in _BRIGHTNESS_KEYS:
            data.pop(k, None)
    if any(k in new_data for k in _COLOUR_KEYS):
        for k in _COLOUR_KEYS:
            data.pop(k, None)
    data.update(new_data)
    return ("turn_on", data, new[2])


def rgb_color(xy: tuple[float, float]) -> list[int]:
    """The RGB colour a colour bulb reports at an xy colour (Home Assistant
    works it out the same way), for the dashboard to show."""
    return list(color_xy_to_RGB(*xy))


def light_rgb(light: Light) -> list[int]:
    """The RGB colour a colour bulb reports at `light`: for a white, sent as
    a colour temperature, the one Home Assistant gives that."""
    if light.as_temperature:
        return list(color_hs_to_RGB(*color_temperature_to_hs(light.kelvin)))
    return rgb_color(light.xy_color)


class Sender:
    """Calls light actions as Hue-Lite: a context with no user, so the change
    isn't taken for someone else's, linked to what caused it (an action call,
    a dimmer press) so the logbook can say.

    Commands don't pile up behind a slow or unreachable bulb (Zigbee sends to
    a bulb one request at a time, and an unanswered one takes seconds to fail,
    holding up everything after it, yours included): a command for a light
    that's still being sent the last one waits, replacing any already
    waiting, so only the latest goes."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # Contexts of Hue-Lite's own light changes: enough that a bulb's slow
        # report isn't forgotten (and taken for someone else's change) while a
        # big home is sent a burst of commands.
        self._ours: dict[str, None] = {}
        # Lights a command is on its way to, and the latest command waiting for each.
        self._sending: set[str] = set()
        self._waiting: dict[str, Command] = {}

    def is_ours(self, context: Context) -> bool:
        """Whether a change came from Hue-Lite."""
        return context.id in self._ours

    def _modes(self, entity_id: str) -> list[str] | None:
        state = self.hass.states.get(entity_id)
        return state.attributes.get("supported_color_modes") if state else None

    def has_colour(self, entity_id: str) -> bool:
        modes = self._modes(entity_id)
        # Unknown: send colour, which Home Assistant converts if it has to.
        return modes is None or bool(COLOUR_MODES.intersection(modes))

    async def send(self, lights: list[str], light: Light, transition: float, parent: Context | None = None) -> None:
        """Turn lights on at `light`: its xy colour on bulbs with colour, its
        colour temperature on the rest, and on any bulb with colour
        temperatures when it's a white. A light with a richer colour (a
        colour scene's) sends it to Philips Hue colour bulbs, which show more
        than the others."""
        colour = [
            entity_id
            for entity_id in lights
            if self.has_colour(entity_id) and not (light.as_temperature and "color_temp" in (self._modes(entity_id) or ()))
        ]
        white = [entity_id for entity_id in lights if entity_id not in colour]
        rich = [entity_id for entity_id in colour if light.rich_xy and wide_gamut(self.hass, entity_id)]
        colour = [entity_id for entity_id in colour if entity_id not in rich]
        await asyncio.gather(
            *([self.call("turn_on", colour, parent=parent, **light.colour_data(), transition=transition)] if colour else []),
            *([self.call("turn_on", rich, parent=parent, **light.colour_data(rich=True), transition=transition)] if rich else []),
            *([self.call("turn_on", white, parent=parent, **light.white_data(), transition=transition)] if white else []),
        )

    async def call(self, service: str, lights: list[str], *, parent: Context | None = None, **data: Any) -> None:
        """Call a light action (`turn_on` or `turn_off`) for lights. At 1%
        brightness, Philips Hue bulbs receive raw `brightness: 2` (below Home
        Assistant's 1% rounding of 3)."""
        lights = list(dict.fromkeys(lights))
        if service == "turn_on" and (pct := data.get("brightness_pct")) is not None and 0 < pct <= 1:
            deep = [light for light in lights if deep_dimming(self.hass, light)]
            if deep:
                normal = [light for light in lights if light not in deep]
                deep_data = {**data, "brightness": HUE_MIN_BRIGHTNESS}
                deep_data.pop("brightness_pct", None)
                batches: list[tuple[list[str], Command]] = [(deep, (service, deep_data, parent))]
                if normal:
                    batches.append((normal, (service, data, parent)))
                await self._enqueue(batches)
                return
        await self._enqueue([(lights, (service, data, parent))])

    async def _enqueue(self, batches: list[tuple[list[str], Command]]) -> None:
        waiting: list[str] = []
        merged: dict[tuple[int, int], Command] = {}
        for lights, command in batches:
            for light in lights:
                if (prev := self._waiting.get(light)) is not None:
                    # Safe for this loop: prev and command stay referenced by batches / merged.
                    key = (id(prev), id(command))
                    if key not in merged:
                        merged[key] = _merge(prev, command)
                    self._waiting[light] = merged[key]
                else:
                    self._waiting[light] = command
                if light not in self._sending and light not in waiting:
                    waiting.append(light)
        await self._send_waiting(waiting)

    async def _send_waiting(self, lights: list[str]) -> None:
        """Send lights their waiting commands (lights waiting on the same one
        together), releasing each batch as soon as it finishes so a slow bulb
        in one doesn't hold up the rest."""
        if not lights:
            return
        commands: dict[int, tuple[Command, list[str]]] = {}
        for light in lights:
            if (command := self._waiting.pop(light, None)) is not None:
                commands.setdefault(id(command), (command, []))[1].append(light)
        if not commands:
            return
        self._sending.update(light for _, group in commands.values() for light in group)
        results = await asyncio.gather(
            *(self._send_group(command, group) for command, group in commands.values()),
            return_exceptions=True,
        )
        cancelled: BaseException | None = None
        for result in results:
            if isinstance(result, Exception):
                _LOGGER.error("Unexpected error sending light command", exc_info=result)
            elif isinstance(result, BaseException):
                cancelled = result
        if cancelled is not None:
            raise cancelled

    async def _send_group(self, command: Command, group: list[str]) -> None:
        while True:
            try:
                await self._call(*command, group)
            finally:
                self._sending.difference_update(group)
            more = [light for light in group if light in self._waiting and light not in self._sending]
            if not more:
                return
            next_cmds = {id(self._waiting[light]) for light in more}
            if len(next_cmds) == 1:
                command = self._waiting.pop(more[0])
                for light in more[1:]:
                    self._waiting.pop(light)
                group = more
                self._sending.update(group)
                continue
            await self._send_waiting(more)
            return

    async def _call(self, service: str, data: dict[str, Any], parent: Context | None, lights: list[str]) -> None:
        """One light action call. A bulb that doesn't answer (or a command it
        won't take) is logged and doesn't stop the rest."""
        context = Context(parent_id=parent.id if parent else None)
        self._ours[context.id] = None
        if len(self._ours) > 1000:
            self._ours.pop(next(iter(self._ours)))
        try:
            await self.hass.services.async_call(
                LIGHT, service, {ATTR_ENTITY_ID: lights, **data}, blocking=True, context=context
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("Couldn't %s %s: %s", service.replace("_", " "), ", ".join(lights), err)
