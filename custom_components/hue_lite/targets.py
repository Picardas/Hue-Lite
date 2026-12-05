"""Which lights an action, routine or dimmer means, and which lights Hue-Lite
leaves alone."""

from collections.abc import Mapping
from typing import Any

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.target import TargetSelection, async_extract_referenced_entity_ids

LIGHT = "light"


# The registry changes that can exclude a light, or bring it back: a
# light's own, and its device's (a parent's area is its child devices').
# Keep in step with excluded().
EXCLUDING_ENTITY_CHANGES = frozenset({"hidden_by", "entity_category", "labels", "device_id", "area_id"})
EXCLUDING_DEVICE_CHANGES = frozenset({"labels", "area_id", "parent_device_id"})


def _excluded(
    hass: HomeAssistant,
    entity_id: str,
    exclude_label: str,
    entities: er.EntityRegistry,
    devices: dr.DeviceRegistry,
    areas: ar.AreaRegistry,
) -> bool:
    entry = entities.async_get(entity_id)
    if entry is None:
        return False
    if entry.hidden or entry.entity_category or exclude_label in entry.labels:
        return True
    device = devices.async_get(entry.device_id) if entry.device_id else None
    if device and exclude_label in device.labels:
        return True
    area_id = light_area(hass, entry, device)
    area = areas.async_get_area(area_id) if area_id else None
    return bool(area and exclude_label in area.labels)


def excluded(hass: HomeAssistant, entity_id: str, exclude_label: str) -> bool:
    """Whether Hue-Lite leaves a light alone: it's hidden or a config entity,
    or it, its device or its area has the Exclude from lighting label."""
    return _excluded(hass, entity_id, exclude_label, er.async_get(hass), dr.async_get(hass), ar.async_get(hass))


def light_area(hass: HomeAssistant, entry: er.RegistryEntry, device: dr.AnyDeviceEntry | None) -> str | None:
    """The area a light is in: its own, or else its device's. A child device
    (one part of a product) without an area of its own is in its parent's."""
    return entry.area_id or (dr.async_get_effective_area_id(hass, device) if device else None)


# Hue bulbs that show less than gamut C (Hue's widest): gamut A and B, the
# older ones, by their model ids.
NARROW_GAMUT_MODELS = (
    "LCT001", "LCT002", "LCT003", "LCT007", "LLM001",  # gamut B
    "LST001", "LLC005", "LLC006", "LLC007", "LLC010", "LLC011", "LLC012", "LLC013", "LLC014",  # gamut A
)  # fmt: skip


def _philips_device(hass: HomeAssistant, entity_id: str) -> dr.DeviceEntry | None:
    """The Philips or Signify device for `entity_id` (a child device's parent), or None."""
    entry = er.async_get(hass).async_get(entity_id)
    devices = dr.async_get(hass)
    device = devices.async_get(entry.device_id) if entry and entry.device_id else None
    # A child device has no manufacturer or model: its parent's count.
    if isinstance(device, dr.ChildDeviceEntry):
        device = devices.async_get(device.parent_device_id)
    if not isinstance(device, dr.DeviceEntry) or not (device.manufacturer or "").casefold().startswith(("philips", "signify")):
        return None
    return device


def wide_gamut(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether a light is a Philips Hue colour bulb that shows Hue's widest
    colours (gamut C): its manufacturer is Philips or Signify and it isn't
    one of the older models that show less. A light of any other make, or
    with no device, isn't: it's sent the usual colours. A child device (one
    part of a product, like a segment of a light strip) has no manufacturer
    or model of its own, so it's its parent's."""
    state = hass.states.get(entity_id)
    if state is None or "xy" not in (state.attributes.get("supported_color_modes") or ()):
        return False
    if (device := _philips_device(hass, entity_id)) is None:
        return False
    return not any((model or "").upper().startswith(NARROW_GAMUT_MODELS) for model in (device.model_id, device.model))


def deep_dimming(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether a light is a Philips Hue bulb that supports dimming to raw
    brightness 2 (below Home Assistant's 1% rounding of 3)."""
    return _philips_device(hass, entity_id) is not None


def resolve(hass: HomeAssistant, target: Mapping[str, Any] | None, exclude_label: str, reachable: bool = True) -> list[str]:
    """The lights a target means (entity_id, area_id, floor_id, device_id,
    label_id, by Home Assistant's own rules, so a label on a device or area
    counts too), or every light when it's empty. Lights named directly are
    used as they are; the others skip excluded lights and light groups.
    Unavailable lights are left out, unless `reachable` is off."""
    selection = TargetSelection(dict(target or {}))
    if selection.has_any_target:
        selected = async_extract_referenced_entity_ids(hass, selection)
        named, found = selected.referenced, selected.indirectly_referenced
    else:
        named, found = set(), set(hass.states.async_entity_ids(LIGHT))
    prefix = f"{LIGHT}."
    result: set[str] = set()
    for entity_id in named:
        if (
            entity_id.startswith(prefix)
            and (state := hass.states.get(entity_id)) is not None
            and (state.state != STATE_UNAVAILABLE or not reachable)
        ):
            result.add(entity_id)
    indirect = [
        entity_id
        for entity_id in found - named
        if entity_id.startswith(prefix)
        and (state := hass.states.get(entity_id)) is not None
        and (state.state != STATE_UNAVAILABLE or not reachable)
        and not isinstance(state.attributes.get(ATTR_ENTITY_ID), list)
    ]
    if indirect:
        entities, devices, areas = er.async_get(hass), dr.async_get(hass), ar.async_get(hass)
        result.update(
            entity_id for entity_id in indirect if not _excluded(hass, entity_id, exclude_label, entities, devices, areas)
        )
    return sorted(result)


def with_members(hass: HomeAssistant, lights: list[str]) -> list[str]:
    """These lights and, for a light group, the lights in it (and in groups
    in it), each once: Home Assistant checks a group's lights as its own."""
    found: list[str] = []
    seen: set[str] = set()
    waiting = list(lights)
    while waiting:
        if (light := waiting.pop()) in seen:
            continue
        seen.add(light)
        found.append(light)
        state = hass.states.get(light)
        if state and isinstance(members := state.attributes.get(ATTR_ENTITY_ID), list):
            waiting.extend(member for member in members if isinstance(member, str))
    return found


def may_control(hass: HomeAssistant, user: User, lights: list[str]) -> bool:
    """Whether a user may control all these lights, as Home Assistant checks
    for its own light actions (a light group's lights included): an admin
    always may. Hue-Lite changes lights as itself, which Home Assistant
    doesn't check, so it asks this first."""
    return user.is_admin or all(user.permissions.check_entity(light, POLICY_CONTROL) for light in with_members(hass, lights))
