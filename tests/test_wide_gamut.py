"""Hue colour bulbs show more colours than other bulbs, so the colour scenes
that can be richer (including vivid colours in your own scenes and direct
picker previews) are, for them: more vivid, the same colours. Everything
else (other makes, older Hue bulbs, whites, presets) keeps the usual colours.
Not tried on real bulbs."""


import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import color as color_util

from custom_components.hue_lite import dashboard
from custom_components.hue_lite.const import DOMAIN
from custom_components.hue_lite.engine import HueLite
from custom_components.hue_lite.timeline import PALETTES, PRESETS, kelvin_for, richer_xy

from .conftest import Home, action, add_device, add_light, settle, ws
from .test_child_devices import strip

HUE = "Signify Netherlands B.V."


@pytest.fixture(autouse=True)
def first_colours(monkeypatch: pytest.MonkeyPatch) -> None:
    """Colour scenes at the start of their drift: the first light has the
    first colour, the second the second, and so on (in entity id order)."""
    monkeypatch.setattr(HueLite, "_drift_step", staticmethod(lambda palette: 0))


def bulb(
    hass: HomeAssistant,
    name: str,
    manufacturer: str = "",
    model: str = "",
    model_id: str = "",
    modes: tuple[str, ...] = ("xy", "color_temp"),
) -> str:
    """A colour bulb (with a device if it has a maker), switched off."""
    if not manufacturer:
        light = add_light(hass, name, "living_room")
    else:
        device = add_device(hass, name, model=model, manufacturer=manufacturer, model_id=model_id, area="living_room")
        light = add_light(hass, name, device_id=device.id)
    hass.states.async_set(light, "off", {"supported_color_modes": list(modes)})
    return light


def sent(home: Home) -> dict[str, tuple[float, float]]:
    """The xy colour each light was sent."""
    return {light: tuple(c.data["xy_color"]) for c in home.turn_on if "xy_color" in c.data for light in c.data["entity_id"]}


async def test_hue_bulbs_get_richer_colours_than_other_bulbs(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    # Five bulbs in Aurora, spread over its first five colours (all of which
    # can be richer but the fourth): a Hue bulb as ZHA knows it (a model), one
    # as the Hue integration does (a model id), an older Hue bulb (gamut B),
    # a bulb with no device (on the fourth colour) and a bulb of another make.
    # A Hue-made bulb that only does white gets the scene's white.
    zha = bulb(hass, "a_zha", "Philips", model="LCT015")
    hue_integration = bulb(hass, "b_hue", HUE, model="Hue color lamp", model_id="LCA003")
    old = bulb(hass, "c_old", "Philips", model="LCT001")
    bare = bulb(hass, "d_bare")
    ikea = bulb(hass, "e_ikea", "IKEA of Sweden", model="TRADFRI bulb")
    white = bulb(hass, "f_white", "Philips", model="LWB010", modes=("brightness",))
    await action(hass, "apply_preset", {"preset": "aurora", "entity_id": [zha, hue_integration, old, bare, ikea, white]})

    colours = [PALETTES["aurora"].colour(n) for n in range(5)]
    assert sent(home) == {
        zha: colours[0].rich_xy,
        hue_integration: colours[1].rich_xy,
        old: colours[2].xy_color,
        bare: colours[3].xy_color,
        ikea: colours[4].xy_color,
    }
    assert colours[3].rich_xy is None  # Aurora's fourth (soft violet) stays the same for everyone
    assert colours[4].rich_xy is not None  # the other make could have had a richer one
    # They're more vivid, and each at its colour's brightness.
    assert colours[0].rich_xy != colours[0].xy_color
    assert {c.data["entity_id"][0]: c.data["brightness_pct"] for c in home.turn_on if "xy_color" in c.data} == {
        light: colour.brightness_pct for light, colour in zip([zha, hue_integration, old, bare, ikea], colours, strict=True)
    }
    assert [(c.data["entity_id"], c.data["color_temp_kelvin"]) for c in home.turn_on if "color_temp_kelvin" in c.data] == [
        ([white], PALETTES["aurora"].white.kelvin)
    ]


async def test_a_hue_bulb_keeps_its_richer_colour_dimmed_and_drifting(
    hass: HomeAssistant, home: Home, hue_lite: HueLite, monkeypatch: pytest.MonkeyPatch
) -> None:
    lights = [bulb(hass, f"{n}_hue", HUE, model_id="LCT015") for n in range(5)]
    palette = PALETTES["nebula"]

    def richer(step: int) -> dict[str, tuple[float, float]]:
        return {light: palette.colour(n + step).rich_xy or palette.colour(n + step).xy_color for n, light in enumerate(lights)}

    await action(hass, "apply_preset", {"preset": "nebula", "entity_id": lights})
    assert sent(home) == richer(0)

    # Dimmed while they're off, they come on in the scene at that level, each
    # still its richer colour.
    home.turn_on.clear()
    await action(hass, "set_brightness", {"entity_id": lights, "brightness_pct": 50})
    assert sent(home) == richer(0)
    assert {c.data["brightness_pct"] for c in home.turn_on} == {50}

    # A step on in the scene's drift, each has the next colour's (the last the
    # first's), still richer, and still at that share of its brightness.
    monkeypatch.setattr(HueLite, "_drift_step", staticmethod(lambda palette: 1))
    home.turn_on.clear()
    await hue_lite.apply("nebula", lights, 120)
    assert sent(home) == richer(1)
    assert {c.data["brightness_pct"] for c in home.turn_on} == {round(palette.colour(n + 1).brightness_pct * 50 / palette.colour(n).brightness_pct) for n in range(5)}


async def test_a_light_on_a_child_device_is_its_parents_make(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """A segment of a light strip is a child device, with no make of its own:
    its parent's counts."""
    parent, segment = strip(hass, "living_room")
    hass.states.async_set(segment, "off", {"supported_color_modes": ["xy"]})
    colour = PALETTES["nebula"].colour(0)

    # The strip is of another make: the usual colour.
    await action(hass, "apply_preset", {"preset": "nebula", "entity_id": segment})
    assert sent(home) == {segment: colour.xy_color}

    # It's a Hue strip: the richer one.
    dr.async_get(hass).async_update_device(parent.id, manufacturer=HUE, model_id="LCT015")
    home.turn_on.clear()
    await action(hass, "apply_preset", {"preset": "nebula", "entity_id": segment})
    assert sent(home) == {segment: colour.rich_xy}


async def test_a_light_that_does_not_show_colours_the_hue_way_is_left_alone(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """A Hue-made light that doesn't say it does xy colours (a colour
    temperature bulb, or one that only does hue and saturation) gets the
    usual colour."""
    hs = bulb(hass, "a_hs", HUE, model_id="LCT015", modes=("hs",))
    device = add_device(hass, "b_unknown", manufacturer=HUE, model_id="LCT015", area="living_room")
    unknown = add_light(hass, "b_unknown", device_id=device.id)
    hass.states.async_set(unknown, "off")
    await action(hass, "apply_preset", {"preset": "nebula", "entity_id": [hs, unknown]})
    assert sent(home) == {hs: PALETTES["nebula"].colour(0).xy_color, unknown: PALETTES["nebula"].colour(1).xy_color}


async def test_presets_stay_the_same_and_vivid_custom_colours_boost_on_hue(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    hue = bulb(hass, "a_hue", HUE, model_id="LCT015")
    ikea = bulb(hass, "b_ikea", "IKEA of Sweden")

    await action(hass, "apply_preset", {"preset": "rest", "entity_id": [hue, ikea]})
    assert sent(home) == {hue: PRESETS["rest"].xy_color, ikea: PRESETS["rest"].xy_color}

    # A pure corner colour stays identical; a vivid 85-95% colour boosts on Hue.
    msg = {"type": f"{DOMAIN}/save_scene", "name": "Red", "icon": "mdi:waves", "drift_minutes": 3}
    saved_red = ws(
        hass,
        dashboard.websocket_save_scene,
        {**msg, "colours": [{"rgb": [255, 0, 0], "brightness": 60}]},
    )
    red_id = saved_red.send_result.call_args.args[1]["id"]
    red = tuple(hue_lite.custom[red_id]["colours"][0][:2])
    home.turn_on.clear()
    await action(hass, "apply_preset", {"preset": red_id, "entity_id": [hue, ikea]})
    assert sent(home) == {hue: red, ikea: red}

    saved_mint = ws(
        hass,
        dashboard.websocket_save_scene,
        {**msg, "name": "Mint", "colours": [{"rgb": [71, 255, 163], "brightness": 70}]},
    )
    mint_id = saved_mint.send_result.call_args.args[1]["id"]
    mint = tuple(hue_lite.custom[mint_id]["colours"][0][:2])
    home.turn_on.clear()
    await action(hass, "apply_preset", {"preset": mint_id, "entity_id": [hue, ikea]})
    assert sent(home) == {hue: richer_xy(mint), ikea: mint}

    white = bulb(hass, "c_white", HUE, model_id="LTW010", modes=("color_temp",))
    home.turn_on.clear()
    ws(
        hass,
        dashboard.websocket_preview_scene,
        {
            "type": f"{DOMAIN}/preview_scene",
            "lights": [hue, ikea, white],
            "colours": [{"rgb": [71, 255, 163], "brightness": 70}],
        },
    )
    await settle(hass)
    assert sent(home) == {hue: richer_xy(mint), ikea: mint}
    assert [(c.data["entity_id"], c.data["color_temp_kelvin"]) for c in home.turn_on if "color_temp_kelvin" in c.data] == [
        ([white], kelvin_for(mint))
    ]

    # When picking a white temperature, colour+temp bulbs use their white LEDs
    # while xy-only strips follow the temperature's own xy rather than the placeholder RGB.
    xy_only = bulb(hass, "d_xy_only", "IKEA of Sweden", modes=("xy",))
    home.turn_on.clear()
    ws(
        hass,
        dashboard.websocket_preview_scene,
        {
            "type": f"{DOMAIN}/preview_scene",
            "lights": [hue, ikea, white, xy_only],
            "kelvin": 6500,
            "colours": [{"rgb": [255, 180, 100], "brightness": 70}],
        },
    )
    await settle(hass)
    cool_xy = tuple(round(v, 4) for v in color_util.color_hs_to_xy(*color_util.color_temperature_to_hs(6500)))
    assert sent(home) == {xy_only: cool_xy}
    assert {light: c.data["color_temp_kelvin"] for c in home.turn_on if "color_temp_kelvin" in c.data for light in c.data["entity_id"]} == {
        hue: 6500,
        ikea: 6500,
        white: 6500,
    }
