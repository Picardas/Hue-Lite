"""The settings every dashboard shares, kept by Hue-Lite: each room's and
light's scenes, and each Hue dimmer's lights and scenes."""

from typing import Any
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import probatio as vol
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.lovelace.const import STORAGE_DASHBOARD_CREATE_FIELDS
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.hue_lite import dashboard, dimmers, shared
from custom_components.hue_lite.engine import HueLite, _stored
from custom_components.hue_lite.shared import DIMMER_DEFAULT, SPOT_DEFAULT, TILE_SCENES
from custom_components.hue_lite.timeline import PALETTES, PRESETS, SCENE_CYCLE

from .conftest import Home, action, add_device, add_light, change_options, natural, on, ours, press, settle, tick, ws


def events(connection: Mock) -> list[dict[str, Any]]:
    return [call.args[0]["event"] for call in connection.send_message.call_args_list]


async def test_scenes_are_shared_and_kept(hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite) -> None:
    open_dashboard = ws(hass, dashboard.websocket_subscribe)
    assert events(open_dashboard)[0]["layouts"] == {}
    assert events(open_dashboard)[0]["dimmer_default"]["hidden"] == ["golden_hour", "nebula", "aurora", "ember", "forest", "moonlight"]

    # A room's scenes, set from one dashboard, go to every one open...
    living = {"order": ["relax", "natural"], "hidden": ["nebula"]}
    other = ws(hass, dashboard.websocket_set_scenes, {"key": "living_room", "scenes": living})
    other.send_result.assert_called_once()
    assert events(open_dashboard)[-1]["layouts"] == {"living_room": living}

    # ...and are kept across a restart.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.layouts == {"living_room": living}

    # None puts a room back to the default; a dashboard closing stops what it's sent.
    ws(hass, dashboard.websocket_set_scenes, {"key": "living_room", "scenes": None})
    assert entry.runtime_data.layouts == {}
    sent = len(events(open_dashboard))
    open_dashboard.subscriptions[1]()
    ws(hass, dashboard.websocket_set_scenes, {"key": "bedroom", "scenes": living})
    assert len(events(open_dashboard)) == sent


async def test_only_real_scenes_are_taken(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    def set_scenes(order: list[str]) -> Mock:
        return ws(hass, dashboard.websocket_set_scenes, {"key": "x", "scenes": {"order": order, "hidden": []}})

    set_scenes(["relax", "relax"]).send_result.assert_called_once()
    assert hue_lite.layouts["x"] == {"order": ["relax"], "hidden": []}
    assert set_scenes(["sleep"]).send_error.call_args.args[1] == "unknown_scene"


async def test_the_lights_dashboard_is_added_once(hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite) -> None:
    def config() -> dict[str, Any]:
        return ws(hass, dashboard.websocket_config).send_result.call_args.args[1]

    def claim(release: bool = False, admin: bool = True) -> bool:
        connection = ws(hass, dashboard.websocket_claim_dashboard, {"release": release}, admin=admin)
        return connection.send_result.call_args.args[1]["claimed"]

    # The first admin's browser to ask adds it; any other open at the time doesn't.
    assert config()["add_dashboard"]
    with pytest.raises(Unauthorized):
        claim(admin=False)
    assert claim()
    assert not claim()
    assert not config()["add_dashboard"]

    # If adding it failed, the claim's given back for the next try.
    assert not claim(release=True)
    assert claim()

    # Added, it isn't added again after a restart (so one you delete stays deleted)...
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert not config()["add_dashboard"]

    # ...until the option's turned off (when it isn't added at all) and on again.
    await change_options(hass, dashboard=False)
    assert not config()["add_dashboard"]
    assert not claim()
    await change_options(hass, dashboard=True)
    assert config()["add_dashboard"]


def test_the_dashboard_is_one_home_assistant_takes() -> None:
    """What the script asks Home Assistant for (as in addDashboard in
    hue-lite.js) passes its own check for a new dashboard."""
    schema = vol.Schema(STORAGE_DASHBOARD_CREATE_FIELDS)
    schema(
        {
            "url_path": "lights",
            "allow_single_word": True,
            "mode": "storage",
            "title": "Lights",
            "icon": "mdi:lightbulb-group",
            "show_in_sidebar": True,
            "require_admin": False,
        }
    )


async def test_a_dimmers_lights_and_scenes(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    config = ws(hass, dashboard.websocket_config).send_result.call_args.args[1]
    assert [(d["id"], d["area_id"]) for d in config["dimmers"]] == [(dimmer.id, "living_room")]

    def set_dimmer(admin: bool = True, device_id: str = dimmer.id, **changes: Any) -> Mock:
        return ws(hass, dashboard.websocket_set_dimmer, {"device_id": device_id, **changes}, admin=admin)

    # By default it controls its area, starting with Natural light.
    await press(hass, dimmer, "on_short_release")
    assert natural(hass) == ["light.living_room"]

    # Set to control the bedroom instead, stepping through Relax and Nebula.
    set_dimmer(lights=["light.bedroom"], scenes={"order": ["relax", "nebula", "natural"], "hidden": ["natural"]})
    home.turn_on.clear()
    seen = []
    for _ in range(3):
        await press(hass, dimmer, "on_short_release")
        seen.append(hue_lite.scenes["light.bedroom"])
        hass.states.async_set("light.bedroom", "on", context=ours(hue_lite))
    assert seen == ["relax", "nebula", "relax"]
    assert home.touched() == {"light.bedroom"}

    # Back to the defaults: its area again, from Natural light.
    set_dimmer(lights=None, scenes=None)
    assert hue_lite.dimmer_settings == {}

    # Only admins can change a dimmer, and only a Hue dimmer.
    with pytest.raises(Unauthorized):
        set_dimmer(admin=False, lights=["light.bedroom"])
    other = add_device(hass, "remote", model="TRADFRI")
    assert set_dimmer(device_id=other.id, lights=["light.bedroom"]).send_error.call_args.args[1] == "not_found"
    assert hue_lite.dimmer_settings == {}


async def test_a_dimmer_keeps_up_with_its_lights(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Its lights keep up with new entity ids and are dropped when deleted,
    and so are the scenes shown for a light on its own; a deleted dimmer is
    forgotten."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    hue_lite.set_dimmer(dimmer.id, lights=["light.bedroom", "light.living_room"])
    mine = {"order": ["relax"], "hidden": []}
    hue_lite.set_layout("bedroom|light.bedroom", mine)
    hue_lite.set_layout("living_room|light.living_room", mine)
    entities = er.async_get(hass)
    entities.async_update_entity("light.bedroom", new_entity_id="light.master")
    entities.async_remove("light.living_room")
    await hass.async_block_till_done()
    assert hue_lite.dimmer_settings == {dimmer.id: {"lights": ["light.master"]}}
    assert hue_lite.layouts == {"bedroom|light.master": mine}

    dr.async_get(hass).async_remove_device(dimmer.id)
    await hass.async_block_till_done()
    assert hue_lite.dimmer_settings == {}


async def test_commands_need_hue_lite_and_a_limit(
    hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only so many rooms and lights keep scenes of their own (two, here),
    # including new scenes shown in several rooms...
    monkeypatch.setattr(dashboard, "MAX_LAYOUTS", 2)

    def set_scenes(key: str) -> Mock:
        return ws(hass, dashboard.websocket_set_scenes, {"key": key, "scenes": {"order": [], "hidden": []}})

    set_scenes("living_room").send_result.assert_called_once()
    sea = ws(
        hass,
        dashboard.websocket_save_scene,
        {
            "name": "Sea",
            "icon": "",
            "colours": [{"rgb": [0, 0, 255], "brightness": 20}],
            "show": {"layouts": ["living_room", "bedroom", "kitchen", "bedroom"]},
        },
    ).send_result.call_args.args[1]["id"]
    assert set(hue_lite.layouts) == {"living_room", "bedroom"}
    assert sea in hue_lite.layouts["living_room"]["order"]
    assert sea in hue_lite.layouts["bedroom"]["order"]
    assert set_scenes("kitchen").send_error.call_args.args[1] == "too_many"
    set_scenes("living_room").send_result.assert_called_once()

    # ...and none answer while Hue-Lite isn't set up.
    assert await hass.config_entries.async_unload(entry.entry_id)
    for command in (
        dashboard.websocket_config,
        dashboard.websocket_claim_dashboard,
        dashboard.websocket_subscribe,
        dashboard.websocket_set_scenes,
        dashboard.websocket_set_dimmer,
        dashboard.websocket_press,
        dashboard.websocket_save_scene,
        dashboard.websocket_preview_scene,
        dashboard.websocket_end_preview,
        dashboard.websocket_delete_scene,
    ):
        assert ws(hass, command, {}, validate=False).send_error.call_args.args[1] == "not_loaded"


async def test_a_dimmer_keeps_at_least_one_scene(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Every scene hidden would leave On nothing to step through (it would
    quietly fall back to the default ones the card shows hidden), so that's
    turned down; the dimmer keeps its scenes."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    every = [*SCENE_CYCLE, *PALETTES]

    def set_scenes(order: list[str], hidden: list[str]) -> Mock:
        return ws(hass, dashboard.websocket_set_dimmer, {"device_id": dimmer.id, "scenes": {"order": order, "hidden": hidden}})

    assert set_scenes(every, every).send_error.call_args.args[1] == dashboard.ERR_NO_SCENES
    assert set_scenes([], []).send_error.call_args.args[1] == dashboard.ERR_NO_SCENES
    assert hue_lite.dimmer_settings == {}

    # One shown is enough.
    set_scenes(every, every[1:]).send_result.assert_called_once()
    await press(hass, dimmer, "on_short_release")
    assert hue_lite.scenes["light.living_room"] == every[0]


async def test_scenes_behind_more_are_kept_and_checked(
    hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite
) -> None:
    """A room can choose which scenes sit behind More (including none), in
    order at the end, kept across a reload; unknown scenes in `more` are
    refused, and dimmers don't keep `more`."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")

    def set_room(scenes: dict[str, Any]) -> Mock:
        return ws(hass, dashboard.websocket_set_scenes, {"key": "living_room", "scenes": scenes})

    # Scenes in `more` move to the end of `order` (and duplicates are dropped).
    set_room({"order": ["ember", "relax", "natural"], "hidden": [], "more": ["ember", "ember"]}).send_result.assert_called_once()
    expected = {"order": ["relax", "natural", "ember"], "hidden": [], "more": ["ember"]}
    assert hue_lite.layouts["living_room"] == expected

    # Kept across a restart.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.layouts["living_room"] == expected

    # All scenes can be moved in front of More (`more: []`).
    set_room({"order": ["relax", "natural"], "hidden": [], "more": []}).send_result.assert_called_once()
    assert entry.runtime_data.layouts["living_room"] == {"order": ["relax", "natural"], "hidden": [], "more": []}

    # Unknown scenes in `more` are refused; dimmers drop `more`.
    assert set_room({"order": ["relax"], "hidden": [], "more": ["sleep"]}).send_error.call_args.args[1] == "unknown_scene"
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": dimmer.id, "scenes": {"order": ["relax", "ember"], "hidden": [], "more": ["ember"]}},
    ).send_result.assert_called_once()
    assert entry.runtime_data.dimmer_settings[dimmer.id]["scenes"] == {"order": ["relax", "ember"], "hidden": []}


async def test_custom_scene_keeps_a_rooms_more_up_to_date(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """A new custom scene joins `more` at the end when a room has scenes behind
    More, stays in front when `more` is empty, and is removed from `more`
    when deleted."""
    hue_lite.set_layout("living_room", {"order": ["relax", "ember"], "hidden": [], "more": ["ember"]})
    hue_lite.set_layout("bedroom", {"order": ["relax", "ember"], "hidden": [], "more": []})

    sea = ws(
        hass,
        dashboard.websocket_save_scene,
        {
            "name": "Sea",
            "icon": "",
            "colours": [{"rgb": [0, 0, 255], "brightness": 20}],
            "show": {"layouts": ["living_room", "bedroom"]},
        },
    ).send_result.call_args.args[1]["id"]
    assert hue_lite.layouts["living_room"] == {"order": ["relax", "ember", sea], "hidden": [], "more": ["ember", sea]}
    assert hue_lite.layouts["bedroom"] == {"order": ["relax", "ember", sea], "hidden": [], "more": []}

    ws(hass, dashboard.websocket_delete_scene, {"scene": sea}).send_result.assert_called_once()
    assert hue_lite.layouts["living_room"] == {"order": ["relax", "ember"], "hidden": [], "more": ["ember"]}
    assert hue_lite.layouts["bedroom"] == {"order": ["relax", "ember"], "hidden": [], "more": []}


async def test_wall_switch_toggles_and_quick_flips_scenes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    """A SONOFF ZBMINIR2 wall switch defaults to its area with kind='switch';
    flipping from off turns on to its first scene, quick flips within 4s step
    through its scenes, flipping later turns off, and flipping right back on
    before bulbs report off turns them back on."""
    switch_dev = add_device(hass, "hall_switch", model="ZBMINIR2", area="living_room")
    config = ws(hass, dashboard.websocket_config).send_result.call_args.args[1]
    assert [(d["id"], d["kind"], d["area_id"]) for d in config["dimmers"]] == [(switch_dev.id, "switch", "living_room")]

    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": switch_dev.id, "scenes": {"order": ["cool_bright", "natural"], "hidden": []}},
    ).send_result.assert_called_once()

    # First flip from off: Cool bright.
    await press(hass, switch_dev, "toggle")
    assert hue_lite.scenes == {"light.living_room": "cool_bright"}
    on(hass, hue_lite, "light.living_room")

    # Quick flip within 4s: steps to Natural light, then back to Cool bright.
    freezer.tick(1)
    await press(hass, switch_dev, "toggle")
    assert hue_lite.scenes == {"light.living_room": "natural"}
    on(hass, hue_lite, "light.living_room")

    freezer.tick(1)
    await press(hass, switch_dev, "toggle")
    assert hue_lite.scenes == {"light.living_room": "cool_bright"}
    on(hass, hue_lite, "light.living_room")

    # Flipping after the 4s window turns the lights off.
    freezer.tick(5)
    home.turn_off.clear()
    await press(hass, switch_dev, "toggle")
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]

    # Flipping back on within 4s before the bulb reports off turns it back on.
    freezer.tick(1)
    home.turn_on.clear()
    await press(hass, switch_dev, "toggle")
    assert [c.data["entity_id"] for c in home.turn_on] == [["light.living_room"]]
    assert hue_lite.scenes == {"light.living_room": "cool_bright"}


async def test_wall_switch_with_one_scene_toggles_cleanly(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """With only one scene shown (and custom chosen lights), flipping a wall
    switch toggles on and off straight away even before the bulb reports on."""
    switch_dev = add_device(hass, "bed_switch", model="ZBMINIR2", area="living_room")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {
            "device_id": switch_dev.id,
            "lights": ["light.bedroom"],
            "scenes": {"order": ["cool_bright", "natural"], "hidden": ["natural"]},
        },
    ).send_result.assert_called_once()

    await press(hass, switch_dev, "toggle")
    assert hue_lite.scenes == {"light.bedroom": "cool_bright"}
    assert home.touched() == {"light.bedroom"}

    # Immediately flipping again (while light.bedroom is still reporting off)
    # turns it off rather than re-sending Cool bright.
    await press(hass, switch_dev, "toggle")
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.bedroom"]]


async def test_wall_switch_explicit_commands_and_kind_isolation(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Explicit on/off commands on a ZBMINIR2 never invert, and a Hue dimmer
    ignores ZBMINIR2 commands (such as ZCL 'on') while ZBMINIR2 ignores dimmer
    commands."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    switch_dev = add_device(hass, "wall_switch", model="ZBMINIR2", area="bedroom")

    # Hue dimmer ignores ZCL 'on' and 'toggle'; ZBMINIR2 ignores 'on_short_release'.
    await press(hass, dimmer, "on")
    await press(hass, dimmer, "toggle")
    await press(hass, switch_dev, "on_short_release")
    assert home.turn_on == [] and home.turn_off == []

    # Explicit 'on' on ZBMINIR2 steps scenes even while on; 'off' turns off.
    await press(hass, switch_dev, "on")
    assert natural(hass) == ["light.bedroom"]
    on(hass, hue_lite, "light.bedroom")
    await press(hass, switch_dev, "on")
    assert hue_lite.scenes["light.bedroom"] == "energize"
    await press(hass, switch_dev, "off")
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.bedroom"]]


async def test_wall_switch_routine_fade_and_dashboard_override(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    """Flipping off an evening-routine light and back on within 4s (even
    across an unsolicited mid-fade state report) turns it back on, and
    changing a multi-scene light from the dashboard within 4s makes the next
    flip turn it off instead of stepping."""
    switch_dev = add_device(hass, "hall_switch", model="ZBMINIR2", area="living_room")
    await tick(hass, freezer, "17:00")
    on(hass, hue_lite, "light.living_room")
    assert hue_lite.scenes["light.living_room"] == "routine"

    # Flip off from evening routine; unsolicited mid-fade brightness report
    # doesn't clear _turned_off, so flipping right back on turns it on.
    home.turn_off.clear()
    await press(hass, switch_dev, "toggle")
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]

    hass.states.async_set("light.living_room", "on", {"brightness": 80})
    await settle(hass)
    freezer.tick(1)
    home.turn_on.clear()
    await press(hass, switch_dev, "toggle")
    assert [c.data["entity_id"] for c in home.turn_on] == [["light.living_room"]]
    assert hue_lite.scenes["light.living_room"] == "natural"
    on(hass, hue_lite, "light.living_room")

    # Dashboard changes the light to Rest within 4s; the next flip turns off
    # rather than stepping the switch cycle.
    freezer.tick(1)
    await action(hass, "apply_preset", {"entity_id": "light.living_room", "preset": "rest"})
    on(hass, hue_lite, "light.living_room")
    freezer.tick(1)
    home.turn_off.clear()
    await press(hass, switch_dev, "toggle")
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]


async def test_wall_switch_with_excluded_chosen_light(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """An excluded light included in a switch's chosen list doesn't block
    single-scene double-flip turn-off."""
    switch_dev = add_device(hass, "garden_switch", model="ZBMINIR2", area="living_room")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {
            "device_id": switch_dev.id,
            "lights": ["light.bedroom", "light.garden"],
            "scenes": {"order": ["cool_bright", "natural"], "hidden": ["natural"]},
        },
    ).send_result.assert_called_once()

    await press(hass, switch_dev, "toggle")
    assert hue_lite.scenes == {"light.bedroom": "cool_bright"}

    await press(hass, switch_dev, "toggle")
    assert set(home.turn_off[-1].data["entity_id"]) == {"light.bedroom", "light.garden"}


async def test_dimmer_and_spot_defaults_cover_all_scenes(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Both DIMMER_DEFAULT and SPOT_DEFAULT list every built-in tile scene, and
    shared() exposes SPOT_DEFAULT starting with Nightlight, Rest and Relax."""
    for default in (DIMMER_DEFAULT, SPOT_DEFAULT):
        assert set(default["order"]) == TILE_SCENES
        assert len(default["order"]) == len(TILE_SCENES)
    assert [s for s in SPOT_DEFAULT["order"] if s not in SPOT_DEFAULT["hidden"]] == ["nightlight", "rest", "relax"]
    assert hue_lite.shared()["spot_default"] == SPOT_DEFAULT


async def test_tap_dial_buttons_one_to_four(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    """Hue Tap Dial (RDM002) Buttons 1–4 control room lights, bedside/spot
    lights (unset by default), combined off, and other-rooms or whole-home
    off."""
    dial = add_device(hass, "tap_dial", model="RDM002", area="bedroom")
    dr.async_get(hass).async_update_device(dial.id, name=None)
    config = ws(hass, dashboard.websocket_config).send_result.call_args.args[1]
    assert [(d["id"], d["kind"], d["name"], d["area_id"]) for d in config["dimmers"]] == [
        (dial.id, "tap_dial", "Tap dial", "bedroom")
    ]

    bedside = add_light(
        hass, "bedside", "bedroom", manufacturer="Signify Netherlands B.V.", model="LTA001", modes=("color_temp",)
    )

    async def tap(num: int) -> None:
        await press(hass, dial, f"button_{num}_short_release")

    # Spot is unset by default, so Button 2 does nothing until chosen.
    await tap(2)
    assert home.turn_on == []

    # Configure Room = light.bedroom, Spot = bedside lamp.
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": dial.id, "lights": ["light.bedroom"], "spot": [bedside]},
    ).send_result.assert_called_once()

    # Button 2 turns the White Ambiance bedside lamp on in Nightlight (2000 K, raw 2).
    await tap(2)
    assert hue_lite.scenes[bedside] == "nightlight"
    sent = home.turn_on[-1].data
    assert sent["entity_id"] == [bedside]
    assert sent["brightness"] == 2
    assert sent["color_temp_kelvin"] == 2000
    on(hass, hue_lite, bedside)

    # Quick Button 2 steps to Rest; after > 4s, Button 2 toggles it off.
    freezer.tick(1)
    await tap(2)
    assert hue_lite.scenes[bedside] == "rest"
    on(hass, hue_lite, bedside)
    freezer.tick(5)
    home.turn_off.clear()
    await tap(2)
    assert [c.data["entity_id"] for c in home.turn_off] == [[bedside]]

    # Button 1 turns bedroom on; Button 4 turns off other rooms only (not bedroom/bedside).
    home.turn_off.clear()
    await tap(1)
    on(hass, hue_lite, "light.bedroom", "light.living_room")
    await tap(4)
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]

    # Button 4 set to whole_home turns off everything and resets room/spot cycles
    # even before bulbs report off.
    ws(hass, dashboard.websocket_set_dimmer, {"device_id": dial.id, "button_4": "whole_home"}).send_result.assert_called_once()
    home.turn_off.clear()
    await tap(4)
    assert set(home.turn_off[-1].data["entity_id"]) == {"light.living_room", "light.bedroom", bedside}
    freezer.tick(1)
    await tap(1)
    assert natural(hass) == ["light.bedroom"]

    # Button 3 turns off both room and spot, and resets step cycles even before bulbs report off.
    freezer.tick(5)
    await tap(1)
    on(hass, hue_lite, "light.bedroom")
    await tap(2)
    on(hass, hue_lite, bedside)
    home.turn_off.clear()
    await tap(3)
    assert set(home.turn_off[-1].data["entity_id"]) == {"light.bedroom", bedside}
    freezer.tick(1)
    await tap(2)
    assert hue_lite.scenes[bedside] == "nightlight"


async def test_tap_dial_quick_off_disabled_always_steps(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    """With quick_off=False, Tap Dial Buttons 1 and 2 step through their
    cycles instead of turning off after 4s (and a 1-scene cycle stays on)."""
    dial = add_device(hass, "tap_dial", model="RDM002", area="bedroom")
    lamp = add_light(hass, "bedside", "bedroom")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {
            "device_id": dial.id,
            "lights": ["light.bedroom"],
            "spot": [lamp],
            "spot_scenes": {"order": ["nightlight", "rest"], "hidden": ["rest"]},
            "quick_off": False,
        },
    ).send_result.assert_called_once()
    assert hue_lite.dimmer_settings[dial.id]["quick_off"] is False

    await press(hass, dial, "button_1_short_release")
    assert natural(hass) == ["light.bedroom"]
    on(hass, hue_lite, "light.bedroom")

    freezer.tick(10)
    await press(hass, dial, "button_1_short_release")
    assert home.turn_off == []
    assert hue_lite.scenes["light.bedroom"] == "energize"

    # Button 2 has 1 shown scene: pressing while already in it leaves it alone.
    await press(hass, dial, "button_2_short_release")
    assert hue_lite.scenes[lamp] == "nightlight"
    on(hass, hue_lite, lamp)
    freezer.tick(10)
    home.turn_on.clear()
    await press(hass, dial, "button_2_short_release")
    assert home.turn_on == [] and home.turn_off == []

    # Setting quick_off back to True removes the override from stored settings.
    ws(hass, dashboard.websocket_set_dimmer, {"device_id": dial.id, "quick_off": True}).send_result.assert_called_once()
    assert "quick_off" not in hue_lite.dimmer_settings[dial.id]


async def test_tap_dial_rotary_wakes_dims_and_shifts_at_floor(
    hass: HomeAssistant, home: Home, hue_lite: HueLite
) -> None:
    """Rotating a Tap Dial dims the most recently pressed button target (room
    by default, or spot after Button 2), wakes from off at 1% in one command,
    tracks rapid steps, and shifts Down at the floor into Button 2's first
    scene at raw brightness 2."""
    room = add_light(hass, "hue_room", "bedroom", manufacturer="Philips", model="LCT015", modes=("xy", "color_temp"))
    spot = add_light(
        hass, "hue_spot", "bedroom", manufacturer="Signify Netherlands B.V.", model="LCA001", modes=("xy", "color_temp")
    )

    dial = add_device(hass, "tap_dial", model="RDM002", area="bedroom")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": dial.id, "lights": [room], "spot": [spot], "scenes": {"order": ["cool_bright", "relax"], "hidden": []}},
    ).send_result.assert_called_once()

    async def rotate(mode: int | str, size: int) -> None:
        await press(hass, dial, "step_with_on_off", params={"step_mode": mode, "step_size": size})

    # Zero / out-of-range step sizes are ignored cleanly.
    await rotate(0, 0)
    await rotate(1, 256)
    assert home.turn_on == []

    # Turning dial Up from off (room default) wakes in room's first scene at raw 2 in a single command.
    await rotate(0, 38)
    assert len(home.turn_on) == 1
    assert hue_lite.scenes[room] == "cool_bright"
    assert home.turn_on[0].data["brightness"] == 2
    assert home.turn_on[0].data["color_temp_kelvin"] == PRESETS["cool_bright"].kelvin
    hass.states.async_set(room, "on", {"brightness": 2}, context=ours(hue_lite))

    # Turning dial Down at the 1% floor shifts into spot_cycle[0] (Nightlight) at raw 2 in one command,
    # and turning Down again when already at 1% Nightlight does nothing.
    home.turn_on.clear()
    await rotate(1, 38)
    assert len(home.turn_on) == 1
    assert hue_lite.scenes[room] == "nightlight"
    assert home.turn_on[0].data["brightness"] == 2
    assert home.turn_on[0].data["xy_color"] == list(PRESETS["nightlight"].xy_color)
    hass.states.async_set(room, "on", {"brightness": 2}, context=ours(hue_lite))
    home.turn_on.clear()
    await rotate("Down", 38)
    assert home.turn_on == []

    # Pressing Button 2 switches rotary target to spot; Up from off wakes spot in Nightlight at raw 2.
    await press(hass, dial, "button_2_short_release")
    on(hass, hue_lite, spot)
    hass.states.async_set(spot, "off")
    await settle(hass)
    home.turn_on.clear()
    await rotate("StepMode.Up", 1)  # clamped to min 5% step for step_pct when dimming, wakes at 1% from off
    assert len(home.turn_on) == 1
    assert hue_lite.scenes[spot] == "nightlight"
    assert home.turn_on[0].data["brightness"] == 2

    # Rapid Up steps (size=1 -> +5%, then size=200 -> +30% cap) climb from 1% -> 6% -> 36%.
    hass.states.async_set(spot, "on", {"brightness": 2}, context=ours(hue_lite))
    home.turn_on.clear()
    await rotate(0, 1)
    await rotate(0, 200)
    assert [c.data["brightness_pct"] for c in home.turn_on] == [6, 36]

    # Clearing spot falls the dial back to room; Down at the non-Hue 10% floor shifts into
    # nightlight at 1% and an immediate Up before the bulb reports back steps from 1% -> 6%.
    ws(hass, dashboard.websocket_set_dimmer, {"device_id": dial.id, "spot": None}).send_result.assert_called_once()
    non_hue = add_light(hass, "plain_bulb", "bedroom")
    ws(hass, dashboard.websocket_set_dimmer, {"device_id": dial.id, "lights": [non_hue]}).send_result.assert_called_once()
    hue_lite.set_scene([non_hue], "cool_bright")
    hass.states.async_set(non_hue, "on", {"brightness": 26}, context=ours(hue_lite))
    home.turn_on.clear()
    await rotate(1, 38)
    assert hue_lite.scenes[non_hue] == "nightlight"
    assert home.turn_on[0].data["brightness_pct"] == 1
    home.turn_on.clear()
    await rotate(0, 1)
    assert [c.data["brightness_pct"] for c in home.turn_on] == [6]


async def test_tap_dial_settled_hue_bulb_at_raw_two_shifts_on_first_down(
    hass: HomeAssistant, home: Home, hue_lite: HueLite
) -> None:
    """A Hue bulb settled at raw brightness 2 (with no prior burst) shifts
    into Nightlight at raw brightness 2 on the first Tap Dial twist Down."""
    # A bedroom Hue bulb in Relax has settled at raw 2, with no recent twist.
    room = add_light(hass, "hue_settled", "bedroom", manufacturer="Signify Netherlands B.V.", model="LCA008")
    dial = add_device(hass, "tap_dial_settled", model="RDM002", area="bedroom")
    ws(hass, dashboard.websocket_set_dimmer, {"device_id": dial.id, "lights": [room]}).send_result.assert_called_once()
    hue_lite.set_scene([room], "relax")
    hass.states.async_set(room, "on", {"brightness": 2, "supported_color_modes": ["xy", "color_temp"]})

    # Twisting Down once shifts straight to Nightlight at raw 2.
    home.turn_on.clear()
    await press(hass, dial, "step_with_on_off", params={"step_mode": 1, "step_size": 38})
    assert hue_lite.scenes[room] == "nightlight"
    assert len(home.turn_on) == 1
    assert home.turn_on[0].data["brightness"] == 2
    assert home.turn_on[0].data["xy_color"] == list(PRESETS["nightlight"].xy_color)


async def test_tap_dial_validation_and_spot_scenes(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Normal dimmers and wall switches refuse Tap Dial-only settings, bad or
    empty spot_scenes are rejected, and custom scenes in show.spot_dimmers
    join Tap Dials and are cleaned up on deletion."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    dial = add_device(hass, "tap_dial", model="RDM002", area="bedroom")
    switch_dev = add_device(hass, "wall_switch", model="ZBMINIR2", area="living_room")

    for dev_id in (dimmer.id, switch_dev.id):
        for key, value in (
            ("spot", ["light.bedroom"]),
            ("spot_scenes", {"order": ["nightlight"], "hidden": []}),
            ("quick_off", False),
            ("button_4", "whole_home"),
        ):
            res = ws(hass, dashboard.websocket_set_dimmer, {"device_id": dev_id, key: value})
            assert res.send_error.call_args.args[1] == dashboard.ERR_INVALID
    assert (
        ws(
            hass,
            dashboard.websocket_set_dimmer,
            {"device_id": dial.id, "spot_scenes": {"order": ["nightlight"], "hidden": ["nightlight"]}},
        ).send_error.call_args.args[1]
        == dashboard.ERR_NO_SCENES
    )
    assert (
        ws(
            hass,
            dashboard.websocket_set_dimmer,
            {"device_id": dial.id, "spot_scenes": {"order": ["sleep"], "hidden": []}},
        ).send_error.call_args.args[1]
        == dashboard.ERR_UNKNOWN_SCENE
    )

    # Save a custom scene directly into Button 2's spot_scenes (non-Tap-Dials filtered out), then delete it.
    custom_id = ws(
        hass,
        dashboard.websocket_save_scene,
        {
            "name": "Warm Glow",
            "icon": "",
            "colours": [{"rgb": [255, 80, 30], "brightness": 15}],
            "show": {"layouts": [], "dimmers": [], "spot_dimmers": [dial.id, dimmer.id, switch_dev.id]},
        },
    ).send_result.call_args.args[1]["id"]
    assert custom_id in hue_lite.dimmer_settings[dial.id]["spot_scenes"]["order"]
    assert custom_id not in hue_lite.dimmer_settings[dial.id]["spot_scenes"]["hidden"]
    assert dimmer.id not in hue_lite.dimmer_settings and switch_dev.id not in hue_lite.dimmer_settings

    ws(hass, dashboard.websocket_delete_scene, {"scene": custom_id}).send_result.assert_called_once()
    assert custom_id not in hue_lite.dimmer_settings[dial.id]["spot_scenes"]["order"]

    # Deleting the only unhidden custom scene in spot_scenes resets spot_scenes to default immediately.
    only_custom = ws(
        hass,
        dashboard.websocket_save_scene,
        {"name": "Only Custom", "icon": "", "colours": [{"rgb": [255, 60, 20], "brightness": 10}]},
    ).send_result.call_args.args[1]["id"]
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": dial.id, "spot_scenes": {"order": [only_custom, "nightlight"], "hidden": ["nightlight"]}},
    ).send_result.assert_called_once()
    ws(hass, dashboard.websocket_delete_scene, {"scene": only_custom}).send_result.assert_called_once()
    assert "spot_scenes" not in hue_lite.dimmer_settings.get(dial.id, {})


def test_tap_dial_storage_drops_damaged_fields() -> None:
    """Damaged Tap Dial storage values are stripped by _stored, while valid
    Tap Dial fields survive."""
    loaded = _stored(
        {
            "dimmers": {
                "dial_bad": {
                    "spot": ["light.bedroom", 123],
                    "spot_scenes": {"order": ["nightlight"], "hidden": ["nightlight"]},
                    "quick_off": "false",
                    "button_4": "kitchen",
                },
                "dial_valid": {
                    "spot": ["light.bedroom"],
                    "spot_scenes": {"order": ["nightlight", "rest"], "hidden": ["rest"]},
                    "quick_off": False,
                    "button_4": "whole_home",
                },
            }
        }
    )
    assert loaded["dimmers"]["dial_bad"] == {"spot": ["light.bedroom"]}
    assert loaded["dimmers"]["dial_valid"] == {
        "spot": ["light.bedroom"],
        "spot_scenes": {"order": ["nightlight", "rest"], "hidden": ["rest"]},
        "quick_off": False,
        "button_4": "whole_home",
    }


async def test_tap_dial_spot_tracks_renames_and_removal(
    hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite
) -> None:
    """Spot lights strip non-light entities, survive HA reload, track entity
    renames and removals, keep targeting spot on rotation after Button 2, and
    removing the Tap Dial device clears its settings and ignores events."""
    dial = add_device(hass, "tap_dial", model="RDM002", area="bedroom")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {
            "device_id": dial.id,
            "spot": ["light.bedroom", "light.living_room", "switch.other"],
            "spot_scenes": {"order": ["rest", "nightlight"], "hidden": ["nightlight"]},
            "quick_off": False,
            "button_4": "whole_home",
        },
    ).send_result.assert_called_once()
    assert hue_lite.dimmer_settings[dial.id]["spot"] == ["light.bedroom", "light.living_room"]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    hue_lite = entry.runtime_data
    assert hue_lite.dimmer_settings[dial.id] == {
        "spot": ["light.bedroom", "light.living_room"],
        "spot_scenes": {"order": ["rest", "nightlight"], "hidden": ["nightlight"]},
        "quick_off": False,
        "button_4": "whole_home",
    }

    # Button 2 targets spot; rotating the dial wakes the spot lights rather than room.
    await press(hass, dial, "button_2_short_release")
    on(hass, hue_lite, "light.bedroom", "light.living_room")

    entities = er.async_get(hass)
    entities.async_update_entity("light.bedroom", new_entity_id="light.spot_bed")
    await hass.async_block_till_done()
    assert hue_lite.dimmer_settings[dial.id]["spot"] == ["light.spot_bed", "light.living_room"]
    entities.async_remove("light.spot_bed")
    await hass.async_block_till_done()
    assert hue_lite.dimmer_settings[dial.id]["spot"] == ["light.living_room"]

    hass.states.async_set("light.living_room", "off")
    home.turn_on.clear()
    await press(hass, dial, "step_with_on_off", params={"step_mode": 0, "step_size": 38})
    assert [c.data["entity_id"] for c in home.turn_on] == [["light.living_room"]]

    # Removing the Tap Dial removes its stored settings and stops further events.
    dr.async_get(hass).async_remove_device(dial.id)
    await hass.async_block_till_done()
    assert dial.id not in hue_lite.dimmer_settings
    home.turn_on.clear()
    await press(hass, dial, "button_1_short_release")
    assert home.turn_on == []


async def test_wall_switch_empty_cycle_on_white_lights_stays_off(
    hass: HomeAssistant, home: Home, hue_lite: HueLite
) -> None:
    """An empty cycle on white-only lights does not fall back to SCENE_CYCLE
    on explicit on."""
    switch_dev = add_device(hass, "wall_switch", model="ZBMINIR2", area="living_room")
    hass.states.async_set("light.living_room", "off", {"supported_color_modes": ["color_temp"]})
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": switch_dev.id, "scenes": {"order": ["ember", "natural"], "hidden": ["natural"]}},
    ).send_result.assert_called_once()

    home.turn_on.clear()
    await press(hass, switch_dev, "toggle")
    await press(hass, switch_dev, "on")
    assert home.turn_on == []


async def test_tap_dial_burst_from_off_floor_pause_and_off_guard(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, home: Home, hue_lite: HueLite
) -> None:
    """A rapid Tap Dial Up burst from off climbs smoothly before bulbs report
    on; continuous Down stops at the floor until paused; step_size 255 steps
    30%; Button 3 returns the dial to the room; and dimming right after Off
    doesn't switch lights back on."""
    dial = add_device(hass, "tap_dial_burst", model="RDM002", area="bedroom")
    lamp = add_light(hass, "bedside", "bedroom")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"device_id": dial.id, "lights": ["light.bedroom"], "spot": [lamp]},
    ).send_result.assert_called_once()

    async def rotate(mode: int, size: int) -> None:
        await press(hass, dial, "step_with_on_off", params={"step_mode": mode, "step_size": size})

    # Rapid Up from off (bulb still reports off): wakes at 1%, then climbs 1% -> 6% -> 36% (size 255 = 30%).
    await rotate(0, 1)
    await rotate(0, 1)
    await rotate(0, 255)
    assert [c.data["brightness_pct"] for c in home.turn_on] == [1, 6, 36]
    hass.states.async_set("light.bedroom", "on", {"brightness": 92}, context=ours(hue_lite))

    # Continuous Down spin hits 10% floor and stays there (does not immediately turn room to Nightlight).
    home.turn_on.clear()
    await rotate(1, 255)  # 36% -> 10%
    await rotate(1, 38)  # still spinning Down within DIAL_PAUSE -> ignored at floor
    assert [c.data["brightness_pct"] for c in home.turn_on] == [10]
    assert hue_lite.scenes["light.bedroom"] == "natural"

    # After pausing past DIAL_PAUSE, another Down twist shifts into Nightlight at 1%.
    freezer.tick(2)
    home.turn_on.clear()
    await rotate(1, 38)
    assert hue_lite.scenes["light.bedroom"] == "nightlight"
    assert [c.data["brightness_pct"] for c in home.turn_on] == [1]

    # Button 2 targets spot, Button 3 turns both off and resets dial target back to room.
    await press(hass, dial, "button_2_short_release")
    hass.states.async_set(lamp, "on", {"brightness": 100}, context=ours(hue_lite))
    await press(hass, dial, "button_3_short_release")

    # Turning Down right after Off (before bulb reports off) does not turn lights back on.
    home.turn_on.clear()
    await rotate(1, 38)
    assert home.turn_on == []

    # Turning Up wakes the room (not spot), proving Button 3 reset the dial target.
    await rotate(0, 1)
    assert home.turn_on[-1].data["entity_id"] == ["light.bedroom"]

    # Calling dimmers.async_press directly drives the same hardware paths and ignores unknown buttons.
    home.turn_on.clear()
    await dimmers.async_press(hue_lite, dial, "dial_up", Context())
    await dimmers.async_press(hue_lite, dial, "not_a_button", Context())
    assert [c.data["brightness_pct"] for c in home.turn_on] == [16]


async def test_press_command_validation_and_disabled_dimmers(
    hass: HomeAssistant, home: Home, hue_lite: HueLite
) -> None:
    """Disabled dimmers aren't shown in config and can't be pressed; invalid
    devices, buttons and child devices are refused, and turning dimmers off
    refuses press commands."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    disabled = add_device(hass, "disabled_dimmer", model="RWL021", area="bedroom")
    devices = dr.async_get(hass)
    devices.async_update_device(disabled.id, disabled_by=dr.DeviceEntryDisabler.USER)
    other = add_device(hass, "remote", model="TRADFRI", area="living_room")
    child = devices.async_get_or_create_child(
        config_entry_id=dimmer.config_entry_id,
        identifiers={("zha", "child_1")},
        parent_device_id=dimmer.id,
    )

    config = ws(hass, dashboard.websocket_config).send_result.call_args.args[1]
    assert [d["id"] for d in config["dimmers"]] == [dimmer.id]

    def ws_press(device_id: str, button: str) -> Mock:
        return ws(hass, dashboard.websocket_press, {"device_id": device_id, "button": button})

    assert ws_press("missing", "on").send_error.call_args.args[1] == dashboard.ERR_INVALID
    assert ws_press(disabled.id, "on").send_error.call_args.args[1] == dashboard.ERR_INVALID
    assert ws_press(other.id, "on").send_error.call_args.args[1] == dashboard.ERR_INVALID
    assert ws_press(dimmer.id, "toggle").send_error.call_args.args[1] == dashboard.ERR_INVALID
    assert ws_press(child.id, "on").send_error.call_args.args[1] == dashboard.ERR_INVALID

    ws_press(dimmer.id, "on").send_result.assert_called_once()
    await settle(hass)
    assert natural(hass) == ["light.living_room"]

    await change_options(hass, dimmers=False)
    assert ws_press(dimmer.id, "on").send_error.call_args.args[1] == dashboard.ERR_INVALID


async def test_save_scene_ignores_disabled_dimmers(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Disabled dimmers and Tap Dials are ignored in save_scene's show.dimmers
    and show.spot_dimmers, while active ones are updated."""
    active_dimmer = add_device(hass, "active_dimmer", model="RWL021", area="living_room")
    disabled_dimmer = add_device(hass, "disabled_dimmer", model="RWL021", area="living_room")
    active_dial = add_device(hass, "active_dial", model="RDM002", area="bedroom")
    disabled_dial = add_device(hass, "disabled_dial", model="RDM002", area="bedroom")
    devices = dr.async_get(hass)
    devices.async_update_device(disabled_dimmer.id, disabled_by=dr.DeviceEntryDisabler.USER)
    devices.async_update_device(disabled_dial.id, disabled_by=dr.DeviceEntryDisabler.USER)

    scene_id = ws(
        hass,
        dashboard.websocket_save_scene,
        {
            "name": "Evening Amber",
            "icon": "",
            "colours": [{"rgb": [255, 140, 40], "brightness": 40}],
            "show": {
                "layouts": [],
                "dimmers": [active_dimmer.id, disabled_dimmer.id],
                "spot_dimmers": [active_dial.id, disabled_dial.id],
            },
        },
    ).send_result.call_args.args[1]["id"]

    assert scene_id in hue_lite.dimmer_settings[active_dimmer.id]["scenes"]["order"]
    assert scene_id in hue_lite.dimmer_settings[active_dial.id]["spot_scenes"]["order"]
    assert disabled_dimmer.id not in hue_lite.dimmer_settings
    assert disabled_dial.id not in hue_lite.dimmer_settings


def test_stored_hardening_drops_damaged_data_and_caps_collections(monkeypatch: pytest.MonkeyPatch) -> None:
    """Damaged container types, out-of-range settings, bad dimmed levels,
    unhashable scenes and oversized collections are cleaned without failing."""
    # Non-dict containers never crash _stored.
    collapsed = _stored(
        {
            "settings": ["bad"],
            "scenes": 42,
            "custom_scenes": "bad",
            "dimmed": [1, 2],
            "layouts": 99,
            "dimmers": "bad",
        }
    )
    assert collapsed["settings"] == {}
    assert collapsed["scenes"] == {}
    assert collapsed["custom_scenes"] == {}
    assert collapsed["dimmed"] == {}
    assert collapsed["layouts"] == {}
    assert collapsed["dimmers"] == {}

    custom_one = {
        "name": "One",
        "icon": "",
        "colours": [[0.5, 0.4, 50]],
        "white": [50, 3000],
        "drift_minutes": 3,
    }
    monkeypatch.setattr(shared, "MAX_CUSTOM", 1)
    monkeypatch.setattr(shared, "MAX_LAYOUTS", 1)
    loaded = _stored(
        {
            "settings": {
                "evening_weeknights": "yes",
                "evening_weekends": False,
                "wake_up_weekday": "07:15:00",
                "wake_up_weekend": "07:15+01:00",
                "bedtime_weeknight": "99:99",
                "wake_up_fade_minutes": True,
                "bedtime_fade_minutes": 999,
                "evening_brighten_minutes": 30,
                "unknown_setting": True,
            },
            "scenes": {
                "switch.not_light": "relax",
                "light.bad_unhashable": ["relax"],
                "light.unknown": "nope",
                "light.living_room": "relax",
            },
            "dimmed": {
                "switch.not_light": 0.5,
                "light.bool": True,
                "light.zero": 0,
                "light.over": 101,
                "light.nan": float("nan"),
                "light.inf": float("inf"),
                "light.living_room": 0.5,
                "light.bedroom": 50,
            },
            "custom_scenes": {
                "bad_prefix": custom_one,
                "custom_1": custom_one,
                "custom_2": custom_one,
            },
            "layouts": {
                "": {"order": ["relax"], "hidden": []},
                "living_room": {"order": ["relax"], "hidden": []},
                "bedroom": {"order": ["relax"], "hidden": []},
            },
            "dimmers": {
                "d1": {"lights": ["light.living_room", "light.living_room", "switch.fan", 5], "spot": ["sensor.x"]},
            },
            "auto": ["light.living_room", "light.living_room", "switch.fan"],
        }
    )
    assert loaded["settings"] == {
        "evening_weekends": False,
        "wake_up_weekday": "07:15",
        "evening_brighten_minutes": 30,
    }
    assert loaded["scenes"] == {"light.living_room": "relax"}
    assert loaded["dimmed"] == {"light.living_room": 0.5, "light.bedroom": 50}
    assert list(loaded["custom_scenes"]) == ["custom_1"]
    assert list(loaded["layouts"]) == ["living_room"]
    assert loaded["dimmers"] == {"d1": {"lights": ["light.living_room"]}}
    assert loaded["auto"] == ["light.living_room"]
