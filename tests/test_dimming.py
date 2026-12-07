"""Dimming lights in their scenes: each keeps its own light (a colour scene's
colour, Nightlight at night), and a room's worth of lights is worked out at
once rather than light by light."""

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.hue_lite.engine import HueLite
from custom_components.hue_lite.timeline import PALETTES, PRESETS

from .conftest import FRIDAY, Home, action, add_device, add_light, on, ours, set_up, settle, switch, tick
from .test_child_devices import strip


def sent(home: Home) -> dict[str, dict]:
    """The last command each light was sent."""
    return {c.data["entity_id"][0]: c.data for c in home.turn_on}


async def test_lights_in_a_colour_scene_come_on_in_their_own_colours(
    hass: HomeAssistant, home: Home, hue_lite: HueLite
) -> None:
    # Three colour bulbs and a white one in Golden hour, all switched off.
    lamps = [add_light(hass, f"lamp_{n}", "living_room") for n in range(3)]
    white = add_light(hass, "white", "living_room")
    hass.states.async_set(white, "off", {"supported_color_modes": ["color_temp"]})
    await action(hass, "apply_preset", {"preset": "golden_hour", "entity_id": [*lamps, white]})

    # Dimmed to half, each colour bulb comes on in its own colour (in order
    # round them), the white one in the scene's white, all at 50%; they stay
    # in the scene.
    home.turn_on.clear()
    await action(hass, "set_brightness", {"entity_id": [*lamps, white], "brightness_pct": 50})
    palette = PALETTES["golden_hour"]
    step = hue_lite._drift_step(palette)
    for i, lamp in enumerate(sorted(lamps)):
        assert sent(home)[lamp]["xy_color"] == list(palette.colour(i + step).xy_color)
        assert sent(home)[lamp]["brightness_pct"] == 50
    assert sent(home)[white] == {"entity_id": [white], "brightness_pct": 50, "color_temp_kelvin": palette.white.kelvin, "transition": 0.4}
    assert {hue_lite.scenes[light] for light in [*lamps, white]} == {"golden_hour"}


async def test_nightlight_lights_come_on_in_nightlight_at_night(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    # At night, both lights are in Natural light and switched off.
    await tick(hass, freezer, "23:30")
    await action(hass, "natural_light", {"entity_id": ["light.bedroom", "light.living_room"]})
    for light in ("light.bedroom", "light.living_room"):
        hass.states.async_set(light, "off")
    await settle(hass)

    # Dimmed, the bedroom (labelled Nightlight) comes on in Nightlight and
    # the living room in Natural light's night, both at that level.
    home.turn_on.clear()
    await action(hass, "set_brightness", {"entity_id": ["light.bedroom", "light.living_room"], "brightness_pct": 20})
    assert sent(home)["light.bedroom"]["xy_color"] == list(PRESETS["nightlight"].xy_color)
    assert sent(home)["light.living_room"]["xy_color"] == list(hue_lite.natural.light.xy_color)
    assert {data["brightness_pct"] for data in sent(home).values()} == {20}


async def test_dimming_as_the_evening_brightens_keeps_the_wind_down(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, entry: MockConfigEntry
) -> None:
    """Set while the routine's still dim and brightening, a light stays at
    that level until it's brightened, then follows it at that share of its
    full light: winding down later, it goes down too, rather than staying
    at full brightness."""
    await tick(hass, freezer, "16:29")
    hue_lite = await set_up(hass, entry)
    # At 16:30 the routine takes both lights, dim (5%), brightening to Cool
    # bright (100%) by 17:30.
    await tick(hass, freezer, "16:30")
    on(hass, hue_lite, "light.living_room", "light.bedroom")
    await tick(hass, freezer, "16:31")

    # Too dim: the living room's slider takes it to 30%.
    await action(hass, "set_brightness", {"entity_id": "light.living_room", "brightness_pct": 30})
    assert sent(home)["light.living_room"]["brightness_pct"] == 30
    assert "light.living_room" in hue_lite.dimmed

    # While the routine brightens, it's left at 30%; the bedroom follows.
    home.turn_on.clear()
    await tick(hass, freezer, "16:45")
    assert set(sent(home)) == {"light.bedroom"}

    # Brightened, it's at 30% of Cool bright, and in the Nightlight stretch
    # at 30% of Rest.
    await tick(hass, freezer, "17:30")
    assert sent(home)["light.living_room"]["brightness_pct"] == 30
    await tick(hass, freezer, "22:30")
    assert sent(home)["light.living_room"]["brightness_pct"] == round(PRESETS["rest"].brightness_pct * 0.3)


async def test_brightening_a_nightlight_at_night_leaves_the_next_evening_alone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, entry: MockConfigEntry
) -> None:
    """Nightlight is 1%: a dimmer's Up at night is a share of the light
    Natural light gives other lights (Rest), not of that 1%, so the next
    evening the light isn't stuck at full brightness."""
    await tick(hass, freezer, "23:30")
    hue_lite = await set_up(hass, entry)
    for nights in ("switch.hue_lite_evening_routine_sun_thu_nights", "switch.hue_lite_evening_routine_fri_sat_nights"):
        await switch(hass, nights, on=False)
    # The bedroom (labelled Nightlight) is in Natural light at night: Nightlight.
    await action(hass, "natural_light", {"entity_id": "light.bedroom"})
    hass.states.async_set("light.bedroom", "on", {"brightness": 3}, context=ours(hue_lite))

    # Up: 1% to 11%.
    await hue_lite.async_set_brightness(["light.bedroom"], step_pct=10)
    assert sent(home)["light.bedroom"]["brightness_pct"] == 11

    # Friday evening, Natural light is between Relax and Rest: the bedroom
    # gets 11/35 of it, not 11 times it.
    home.turn_on.clear()
    await tick(hass, freezer, f"{FRIDAY} 19:00:00+01:00")
    level = 11 / PRESETS["rest"].brightness_pct
    assert sent(home)["light.bedroom"]["brightness_pct"] == round(hue_lite.natural.light.brightness_pct * level)


async def test_hue_bulbs_get_raw_brightness_one_in_nightlight(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Philips Hue bulbs (colour, white ambiance and child strips) get raw
    brightness 1 in Nightlight; other makes keep brightness_pct 1."""
    hue_colour = add_light(hass, "hue_colour", device_id=add_device(hass, "hue_colour", model="LCA003", manufacturer="Signify Netherlands B.V.", area="living_room").id)
    hue_white = add_light(hass, "hue_white", device_id=add_device(hass, "hue_white", model="LTW010", manufacturer="Philips", area="living_room").id)
    hass.states.async_set(hue_white, "off", {"supported_color_modes": ["color_temp"]})
    ikea = add_light(hass, "ikea", device_id=add_device(hass, "ikea", model="TRADFRI bulb", manufacturer="IKEA of Sweden", area="living_room").id)
    parent, segment = strip(hass, "living_room")
    dr.async_get(hass).async_update_device(parent.id, manufacturer="Signify Netherlands B.V.", model_id="LCT015")

    bulbs = [hue_colour, hue_white, segment, ikea, "light.living_room"]
    await action(hass, "apply_preset", {"preset": "nightlight", "entity_id": bulbs})
    by_light = {light: c.data for c in home.turn_on for light in c.data["entity_id"]}
    for light in (hue_colour, hue_white, segment):
        assert by_light[light]["brightness"] == 1
        assert "brightness_pct" not in by_light[light]
    for light in (ikea, "light.living_room"):
        assert by_light[light]["brightness_pct"] == 1
        assert "brightness" not in by_light[light]


async def test_dimming_to_one_percent_from_off_and_drifting_keeps_raw_one(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    """A Hue bulb dimmed to 1% while off in a colour scene comes on at raw
    brightness 1 and stays at 1% when the scene drifts; 2% uses brightness_pct."""
    hue_bulb = add_light(hass, "hue_lamp", device_id=add_device(hass, "hue_lamp", model="LCT015", manufacturer="Philips", area="living_room").id)
    await action(hass, "apply_preset", {"preset": "ember", "entity_id": hue_bulb})
    home.turn_on.clear()

    await action(hass, "set_brightness", {"entity_id": hue_bulb, "brightness_pct": 1})
    assert home.turn_on[-1].data["brightness"] == 1
    assert "brightness_pct" not in home.turn_on[-1].data

    on(hass, hue_lite, hue_bulb)
    home.turn_on.clear()
    await tick(hass, freezer, "13:01")
    assert home.turn_on[-1].data["brightness"] == 1

    home.turn_on.clear()
    await action(hass, "set_brightness", {"entity_id": hue_bulb, "brightness_pct": 2})
    assert home.turn_on[-1].data["brightness_pct"] == 2


async def test_dimmer_down_reaches_raw_one_on_hue_and_stops_at_ten_on_others(
    hass: HomeAssistant, home: Home, hue_lite: HueLite
) -> None:
    """A Hue dimmer's Down reaches raw brightness 1 on Philips Hue bulbs (and
    stops there), while holding Down on other bulbs stops at 10% even before
    they report back."""
    hue_dev = add_device(hass, "bedside_bulb", model="LTW010", manufacturer="Signify Netherlands B.V.", area="living_room")
    hue_bulb = add_light(hass, "bedside", device_id=hue_dev.id)
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    hass.states.async_set(hue_bulb, "on", {"brightness": 26, "supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.living_room", "on", {"brightness": 128})

    # Down at 26 (~10%): Hue drops to raw brightness 1, non-Hue drops from 50% to 40%.
    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "down_press"})
    await settle(hass)
    by_light = {light: c.data for c in home.turn_on for light in c.data["entity_id"]}
    assert by_light[hue_bulb]["brightness"] == 1
    assert by_light["light.living_room"]["brightness_pct"] == 40

    # Four rapid down_hold events before light.living_room reports back stop at
    # 10% for the non-Hue bulb (30 -> 20 -> 10, then ignored), while the Hue bulb stops at 1.
    hass.states.async_set(hue_bulb, "on", {"brightness": 1, "supported_color_modes": ["color_temp"]}, context=ours(hue_lite))
    home.turn_on.clear()
    for _ in range(4):
        hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "down_hold"})
        await settle(hass)
    assert [c.data["brightness_pct"] for c in home.turn_on if c.data["entity_id"] == ["light.living_room"]] == [30, 20, 10]
    assert [c for c in home.turn_on if hue_bulb in c.data["entity_id"]] == []


async def test_rapid_dimmer_up_steps_from_last_commanded_level(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Rapid Up presses step on from the last commanded percentage without
    waiting for the bulb to report back."""
    hue_dev = add_device(hass, "bedside_bulb", model="LTW010", manufacturer="Signify Netherlands B.V.", area="living_room")
    hue_bulb = add_light(hass, "bedside", device_id=hue_dev.id)
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    hass.states.async_set(hue_bulb, "on", {"brightness": 1, "supported_color_modes": ["color_temp"]})

    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "up_press"})
    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "up_press"})
    await settle(hass)
    assert [c.data["brightness_pct"] for c in home.turn_on] == [11, 21]

    # An external brightness change mid-burst overrides _dial_level, so the next
    # step works from the bulb's new reported brightness (128 = 50%).
    hass.states.async_set(hue_bulb, "on", {"brightness": 128, "supported_color_modes": ["color_temp"]})
    await settle(hass)
    home.turn_on.clear()
    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "up_press"})
    await settle(hass)
    assert home.turn_on[-1].data["brightness_pct"] == 60
