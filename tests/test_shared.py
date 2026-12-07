"""The settings every dashboard shares, kept by Hue-Lite: each room's and
light's scenes, and each Hue dimmer's lights and scenes."""

from typing import Any
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import probatio as vol
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.lovelace.const import STORAGE_DASHBOARD_CREATE_FIELDS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.hue_lite import dashboard
from custom_components.hue_lite.const import DOMAIN
from custom_components.hue_lite.engine import HueLite
from custom_components.hue_lite.timeline import PALETTES, SCENE_CYCLE

from .conftest import Home, action, add_device, change_options, natural, on, ours, settle, tick, ws


def events(connection: Mock) -> list[dict[str, Any]]:
    return [call.args[0]["event"] for call in connection.send_message.call_args_list]


async def test_scenes_are_shared_and_kept(hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite) -> None:
    open_dashboard = ws(hass, dashboard.websocket_subscribe, {"type": f"{DOMAIN}/subscribe"})
    assert events(open_dashboard)[0]["layouts"] == {}
    assert events(open_dashboard)[0]["dimmer_default"]["hidden"] == ["golden_hour", "nebula", "aurora", "ember", "forest", "moonlight"]

    # A room's scenes, set from one dashboard, go to every one open...
    living = {"order": ["relax", "natural"], "hidden": ["nebula"]}
    other = ws(hass, dashboard.websocket_set_scenes, {"type": f"{DOMAIN}/set_scenes", "key": "living_room", "scenes": living})
    other.send_result.assert_called_once()
    assert events(open_dashboard)[-1]["layouts"] == {"living_room": living}

    # ...and are kept across a restart.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.layouts == {"living_room": living}

    # None puts a room back to the default; a dashboard closing stops what it's sent.
    ws(hass, dashboard.websocket_set_scenes, {"type": f"{DOMAIN}/set_scenes", "key": "living_room", "scenes": None})
    assert entry.runtime_data.layouts == {}
    sent = len(events(open_dashboard))
    open_dashboard.subscriptions[1]()
    ws(hass, dashboard.websocket_set_scenes, {"type": f"{DOMAIN}/set_scenes", "key": "bedroom", "scenes": living})
    assert len(events(open_dashboard)) == sent


async def test_only_real_scenes_are_taken(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    def set_scenes(order: list[str]) -> Mock:
        return ws(hass, dashboard.websocket_set_scenes, {"type": f"{DOMAIN}/set_scenes", "key": "x", "scenes": {"order": order, "hidden": []}})

    set_scenes(["relax", "relax"]).send_result.assert_called_once()
    assert hue_lite.layouts["x"] == {"order": ["relax"], "hidden": []}
    assert set_scenes(["sleep"]).send_error.call_args.args[1] == "unknown_scene"


async def test_the_lights_dashboard_is_added_once(hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite) -> None:
    def config() -> dict[str, Any]:
        return ws(hass, dashboard.websocket_config, {"type": f"{DOMAIN}/config"}).send_result.call_args.args[1]

    def claim(release: bool = False, admin: bool = True) -> bool:
        connection = ws(hass, dashboard.websocket_claim_dashboard, {"type": f"{DOMAIN}/claim_dashboard", "release": release}, admin=admin)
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
    config = ws(hass, dashboard.websocket_config, {"type": f"{DOMAIN}/config"}).send_result.call_args.args[1]
    assert [(d["id"], d["area_id"]) for d in config["dimmers"]] == [(dimmer.id, "living_room")]

    async def press() -> None:
        hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "on_short_release"})
        await settle(hass)

    def set_dimmer(admin: bool = True, device_id: str = dimmer.id, **changes: Any) -> Mock:
        return ws(hass, dashboard.websocket_set_dimmer, {"type": f"{DOMAIN}/set_dimmer", "device_id": device_id, **changes}, admin=admin)

    # By default it controls its area, starting with Natural light.
    await press()
    assert natural(hass) == ["light.living_room"]

    # Set to control the bedroom instead, stepping through Relax and Nebula.
    set_dimmer(lights=["light.bedroom"], scenes={"order": ["relax", "nebula", "natural"], "hidden": ["natural"]})
    home.turn_on.clear()
    seen = []
    for _ in range(3):
        await press()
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
        return ws(hass, dashboard.websocket_set_scenes, {"type": f"{DOMAIN}/set_scenes", "key": key, "scenes": {"order": [], "hidden": []}})

    set_scenes("living_room").send_result.assert_called_once()
    sea = ws(
        hass,
        dashboard.websocket_save_scene,
        {
            "type": f"{DOMAIN}/save_scene",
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
        message = {"type": f"{DOMAIN}/set_dimmer", "device_id": dimmer.id, "scenes": {"order": order, "hidden": hidden}}
        return ws(hass, dashboard.websocket_set_dimmer, message)

    assert set_scenes(every, every).send_error.call_args.args[1] == dashboard.ERR_NO_SCENES
    assert set_scenes([], []).send_error.call_args.args[1] == dashboard.ERR_NO_SCENES
    assert hue_lite.dimmer_settings == {}

    # One shown is enough.
    set_scenes(every, every[1:]).send_result.assert_called_once()
    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "on_short_release"})
    await settle(hass)
    assert hue_lite.scenes["light.living_room"] == every[0]


async def test_scenes_behind_more_are_kept_and_checked(
    hass: HomeAssistant, home: Home, entry: MockConfigEntry, hue_lite: HueLite
) -> None:
    """A room can choose which scenes sit behind More (including none), in
    order at the end, kept across a reload; unknown scenes in `more` are
    refused, and dimmers don't keep `more`."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")

    def set_room(scenes: dict[str, Any]) -> Mock:
        return ws(hass, dashboard.websocket_set_scenes, {"type": f"{DOMAIN}/set_scenes", "key": "living_room", "scenes": scenes})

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
        {"type": f"{DOMAIN}/set_dimmer", "device_id": dimmer.id, "scenes": {"order": ["relax", "ember"], "hidden": [], "more": ["ember"]}},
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
            "type": f"{DOMAIN}/save_scene",
            "name": "Sea",
            "icon": "",
            "colours": [{"rgb": [0, 0, 255], "brightness": 20}],
            "show": {"layouts": ["living_room", "bedroom"]},
        },
    ).send_result.call_args.args[1]["id"]
    assert hue_lite.layouts["living_room"] == {"order": ["relax", "ember", sea], "hidden": [], "more": ["ember", sea]}
    assert hue_lite.layouts["bedroom"] == {"order": ["relax", "ember", sea], "hidden": [], "more": []}

    ws(hass, dashboard.websocket_delete_scene, {"type": f"{DOMAIN}/delete_scene", "scene": sea}).send_result.assert_called_once()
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
    config = ws(hass, dashboard.websocket_config, {"type": f"{DOMAIN}/config"}).send_result.call_args.args[1]
    assert [(d["id"], d["kind"], d["area_id"]) for d in config["dimmers"]] == [(switch_dev.id, "switch", "living_room")]

    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"type": f"{DOMAIN}/set_dimmer", "device_id": switch_dev.id, "scenes": {"order": ["cool_bright", "natural"], "hidden": []}},
    ).send_result.assert_called_once()

    async def flip(command: str = "toggle") -> None:
        hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": command})
        await settle(hass)

    # First flip from off: Cool bright.
    await flip()
    assert hue_lite.scenes == {"light.living_room": "cool_bright"}
    on(hass, hue_lite, "light.living_room")

    # Quick flip within 4s: steps to Natural light, then back to Cool bright.
    freezer.tick(1)
    await flip()
    assert hue_lite.scenes == {"light.living_room": "natural"}
    on(hass, hue_lite, "light.living_room")

    freezer.tick(1)
    await flip()
    assert hue_lite.scenes == {"light.living_room": "cool_bright"}
    on(hass, hue_lite, "light.living_room")

    # Flipping after the 4s window turns the lights off.
    freezer.tick(5)
    home.turn_off.clear()
    await flip()
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]

    # Flipping back on within 4s before the bulb reports off turns it back on.
    freezer.tick(1)
    home.turn_on.clear()
    await flip()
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
            "type": f"{DOMAIN}/set_dimmer",
            "device_id": switch_dev.id,
            "lights": ["light.bedroom"],
            "scenes": {"order": ["cool_bright", "natural"], "hidden": ["natural"]},
        },
    ).send_result.assert_called_once()

    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
    assert hue_lite.scenes == {"light.bedroom": "cool_bright"}
    assert home.touched() == {"light.bedroom"}

    # Immediately flipping again (while light.bedroom is still reporting off)
    # turns it off rather than re-sending Cool bright.
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.bedroom"]]


async def test_wall_switch_explicit_commands_and_kind_isolation(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """Explicit on/off commands on a ZBMINIR2 never invert, and a Hue dimmer
    ignores ZBMINIR2 commands (such as ZCL 'on') while ZBMINIR2 ignores dimmer
    commands."""
    dimmer = add_device(hass, "dimmer", model="RWL021", area="living_room")
    switch_dev = add_device(hass, "wall_switch", model="ZBMINIR2", area="bedroom")

    # Hue dimmer ignores ZCL 'on' and 'toggle'; ZBMINIR2 ignores 'on_short_release'.
    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "on"})
    hass.bus.async_fire("zha_event", {"device_id": dimmer.id, "command": "toggle"})
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "on_short_release"})
    await settle(hass)
    assert home.turn_on == [] and home.turn_off == []

    # Explicit 'on' on ZBMINIR2 steps scenes even while on; 'off' turns off.
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "on"})
    await settle(hass)
    assert natural(hass) == ["light.bedroom"]
    on(hass, hue_lite, "light.bedroom")
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "on"})
    await settle(hass)
    assert hue_lite.scenes["light.bedroom"] == "energize"
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "off"})
    await settle(hass)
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
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]

    hass.states.async_set("light.living_room", "on", {"brightness": 80})
    await settle(hass)
    freezer.tick(1)
    home.turn_on.clear()
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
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
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
    assert [c.data["entity_id"] for c in home.turn_off] == [["light.living_room"]]


async def test_wall_switch_with_excluded_chosen_light(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """An excluded light included in a switch's chosen list doesn't block
    single-scene double-flip turn-off."""
    switch_dev = add_device(hass, "garden_switch", model="ZBMINIR2", area="living_room")
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {
            "type": f"{DOMAIN}/set_dimmer",
            "device_id": switch_dev.id,
            "lights": ["light.bedroom", "light.garden"],
            "scenes": {"order": ["cool_bright", "natural"], "hidden": ["natural"]},
        },
    ).send_result.assert_called_once()

    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
    assert hue_lite.scenes == {"light.bedroom": "cool_bright"}

    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    await settle(hass)
    assert set(home.turn_off[-1].data["entity_id"]) == {"light.bedroom", "light.garden"}


async def test_switch_empty_cycle_on_white_lights_does_nothing(hass: HomeAssistant, home: Home, hue_lite: HueLite) -> None:
    """When every shown scene on a switch is a colour scene and its lights are
    white-only, neither toggle nor explicit on falls back to SCENE_CYCLE."""
    switch_dev = add_device(hass, "hall_switch", model="ZBMINIR2", area="living_room")
    hass.states.async_set("light.living_room", "off", {"supported_color_modes": ["color_temp"]})
    ws(
        hass,
        dashboard.websocket_set_dimmer,
        {"type": f"{DOMAIN}/set_dimmer", "device_id": switch_dev.id, "scenes": {"order": ["ember", "natural"], "hidden": ["natural"]}},
    ).send_result.assert_called_once()

    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "toggle"})
    hass.bus.async_fire("zha_event", {"device_id": switch_dev.id, "command": "on"})
    await settle(hass)
    assert home.turn_on == [] and home.turn_off == []
