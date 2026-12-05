"""Hue-Lite's actions: a preset, colour scene or one of your own, the Natural
light scene, the next scene (a Hue dimmer's On button), Auto, and dimming
that keeps a light's scene. Each takes a light target; none means every
light."""

import probatio as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.const import ATTR_AREA_ID, ATTR_DEVICE_ID, ATTR_ENTITY_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .engine import HueLite, async_get_loaded
from .targets import may_control

_IDS = vol.All(cv.ensure_list, [cv.string])
PRESET = vol.All(cv.string, vol.Length(1, 64))

TARGET_KEYS = (ATTR_ENTITY_ID, ATTR_AREA_ID, ATTR_FLOOR_ID, ATTR_DEVICE_ID, ATTR_LABEL_ID)
TARGET = {vol.Optional(key): cv.entity_ids if key == ATTR_ENTITY_ID else _IDS for key in TARGET_KEYS}


@callback
def async_register(hass: HomeAssistant) -> None:
    async def targeted(call: ServiceCall) -> tuple[HueLite, list[str]]:
        """The running Hue-Lite and the call's lights, checked against the
        caller's permissions the way Home Assistant checks its own light
        actions: Hue-Lite then changes them as itself, which Home Assistant
        doesn't check. With a target, every light must be allowed; without
        one, only the allowed ones count."""
        if (running := async_get_loaded(hass)) is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
        found = running.lights(call.data)
        if not call.context.user_id:
            return running, found
        if (user := await hass.auth.async_get_user(call.context.user_id)) is None:
            raise UnknownUser(context=call.context)
        if user.is_admin:
            return running, found
        allowed: list[str] = []
        has_target = any(call.data.get(key) for key in TARGET_KEYS)
        for light in found:
            if may_control(hass, user, [light]):
                allowed.append(light)
            elif has_target:
                raise Unauthorized(context=call.context, entity_id=light, permission=POLICY_CONTROL)
        return running, allowed

    async def apply_preset(call: ServiceCall) -> None:
        running, lights = await targeted(call)
        # One of your own scenes can be named rather than given by its id.
        preset = running.scene_named(call.data["preset"])
        if not running.is_scene(preset):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unknown_scene", translation_placeholders={"scene": preset}
            )
        await running.async_preset(lights, preset, parent=call.context)

    async def natural_light(call: ServiceCall) -> None:
        running, lights = await targeted(call)
        await running.async_natural_light(lights, call.data["follow"], parent=call.context)

    async def next_scene(call: ServiceCall) -> None:
        running, lights = await targeted(call)
        await running.async_next_scene(lights, parent=call.context)

    async def set_auto(call: ServiceCall) -> None:
        running, lights = await targeted(call)
        running.async_set_auto(lights, call.data["auto"])

    async def set_brightness(call: ServiceCall) -> None:
        running, lights = await targeted(call)
        await running.async_set_brightness(lights, call.data["brightness_pct"], parent=call.context)

    # `apply_preset` accepts your own scenes too, so they're checked when called.
    for name, handler, schema in (
        ("apply_preset", apply_preset, {vol.Required("preset"): PRESET}),
        ("natural_light", natural_light, {vol.Optional("follow", default=True): cv.boolean}),
        ("next_scene", next_scene, {}),
        ("set_auto", set_auto, {vol.Required("auto"): cv.boolean}),
        ("set_brightness", set_brightness, {vol.Required("brightness_pct"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100))}),
    ):
        hass.services.async_register(DOMAIN, name, handler, vol.Schema({**schema, **TARGET}))
