"""The timelines (Natural light and the evening routine), the presets, the
colour scenes and the dimmer's cycle."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from homeassistant.util.color import check_point_in_lamps_reach

from custom_components.hue_lite.dashboard import HUE_GAMUT
from custom_components.hue_lite.timeline import (
    PALETTES,
    PRESETS,
    EveningSettings,
    Light,
    SunTimes,
    evening_routine,
    natural_light,
    next_scene,
    noticeable,
    palette_from_stored,
    richer_xy,
)

SUN = SunTimes()  # dawn 06:00, sunrise 06:30, noon 12:00, sunset 18:00, dusk 18:30
SETTINGS = EveningSettings(
    start_before_sunset=90, brighten=60, wind_down=120, nightlight=30,
    bedtime_weeknight=23 * 60, bedtime_weekend=30,
)


def at(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


@pytest.mark.parametrize(
    ("time", "phase", "light"),
    [
        ("03:00", "night", PRESETS["rest"]),
        ("05:59", "night", PRESETS["rest"]),
        ("06:00", "sunrise", PRESETS["rest"]),  # the 5-minute fade into Energize starts at dawn
        ("06:05", "sunrise", PRESETS["energize"]),
        ("07:29", "sunrise", PRESETS["energize"]),
        ("07:30", "morning", PRESETS["energize"]),
        ("12:00", "day", PRESETS["cool_bright"]),
        ("16:29", "day", PRESETS["cool_bright"]),
        ("16:30", "sunset", PRESETS["cool_bright"]),
        ("18:00", "evening", PRESETS["relax"]),
        ("19:30", "night", PRESETS["rest"]),
    ],
)
def test_natural_light(time: str, phase: str, light: Light) -> None:
    target = natural_light(at(time), SUN)
    assert target.phase == phase
    assert target.light == light.rounded()


def test_natural_light_blends() -> None:
    # Halfway through the morning (07:30 -> 12:00) is halfway from Energize to Cool bright.
    target = natural_light(at("09:45"), SUN)
    assert target.light.brightness_pct == 100
    assert target.light.xy_color == pytest.approx(((0.3143 + 0.3812) / 2, (0.3301 + 0.3794) / 2), abs=1e-4)
    # Halfway through the evening (18:00 -> 19:30) is halfway from Relax to Rest.
    assert natural_light(at("18:45"), SUN).light.brightness_pct == round((56 + 35) / 2)


def evening(when: str) -> tuple[str, int, str, str]:
    e = evening_routine(datetime.fromisoformat(when), SUN.sunset, SETTINGS)
    return e.phase, e.light.brightness_pct, e.start, e.bedtime


def test_evening_routine_weeknight() -> None:
    # Thursday: starts 90 min before sunset, bedtime 23:00.
    assert evening("2026-10-22T12:00") == ("day", 5, "16:30", "23:00")
    assert evening("2026-10-22T16:29") == ("day", 5, "16:30", "23:00")
    assert evening("2026-10-22T16:30") == ("evening", 5, "16:30", "23:00")
    assert evening("2026-10-22T17:00") == ("evening", round(5 + 95 / 2), "16:30", "23:00")
    assert evening("2026-10-22T17:30")[:2] == ("evening", 100)
    # Wind down from 21:00: Cool bright -> Relax by 21:45, Relax -> Rest by 22:30.
    assert evening("2026-10-22T21:00")[:2] == ("wind_down", 100)
    assert evening("2026-10-22T21:45")[:2] == ("wind_down", 56)
    assert evening("2026-10-22T22:30")[:2] == ("nightlight", 35)
    assert evening("2026-10-22T23:00")[0] == "night"
    assert evening("2026-10-23T04:59")[0] == "night"
    assert evening("2026-10-23T05:00")[0] == "day"


def test_evening_routine_weekend_bedtime_after_midnight() -> None:
    # Friday night's bedtime is 00:30 on Saturday, and still belongs to Friday.
    assert evening("2026-10-23T23:30")[::3] == ("wind_down", "00:30")
    assert evening("2026-10-24T00:15")[::3] == ("nightlight", "00:30")
    assert evening("2026-10-24T00:30")[0] == "night"
    # Sunday night is a weeknight again.
    assert evening("2026-10-25T23:00")[::3] == ("night", "23:00")


def test_white_bulbs_get_their_own_colour_temperature() -> None:
    # Warm all the way down: converting Nightlight's red would give ~4100 K.
    assert [p.kelvin for p in PRESETS.values()] == [6410, 4000, 2890, 2237, 2000, 2000]
    assert PRESETS["nightlight"].white_data() == {"brightness_pct": 1, "color_temp_kelvin": 2000}
    # Blends blend the colour temperature too: halfway through the morning.
    assert natural_light(at("09:45"), SUN).light.kelvin == round((6410 + 4000) / 2)


def test_colour_scenes_are_colours_hue_bulbs_show() -> None:
    """Every built-in colour scene's colours are inside Hue's gamut C (so
    bulbs show them as meant), at 1-100%, and it drifts every 1-60 minutes,
    as your own scenes must."""
    for scene, palette in PALETTES.items():
        assert 1 <= palette.drift_minutes <= 60, scene
        for x, y, brightness in palette.colours:
            assert check_point_in_lamps_reach((x, y), HUE_GAMUT) and 1 <= brightness <= 100, (scene, x, y)


def test_richer_colours_are_the_same_colours_further_from_white() -> None:
    """A colour scene's richer colours (for Hue bulbs) are each in gamut C,
    for a colour of the scene, the same hue (on the same line from white) and
    more vivid, and the colours with none are left as they are."""
    white = (0.3127, 0.3290)
    richer = 0
    for scene, palette in PALETTES.items():
        assert palette.rich == () or len(palette.rich) == len(palette.colours), scene
        for index, rich in enumerate(palette.rich):
            if rich is None:
                continue
            richer += 1
            x, y, _ = palette.colours[index]
            assert check_point_in_lamps_reach(rich, HUE_GAMUT), (scene, index)
            # On the same line from white (the cross product of the two
            # offsets is nearly nothing), further along it.
            usual, more = (x - white[0], y - white[1]), (rich[0] - white[0], rich[1] - white[1])
            assert abs(usual[0] * more[1] - usual[1] * more[0]) < 0.002, (scene, index)
            assert usual[0] * more[0] + usual[1] * more[1] > usual[0] ** 2 + usual[1] ** 2, (scene, index)
            # Not a different colour: the move is small.
            assert max(abs(rich[0] - x), abs(rich[1] - y)) < 0.04, (scene, index)
            assert palette.colour(index).rich_xy == rich
    assert richer
    # Moonlight's pastels, and your own scenes, have none.
    assert PALETTES["moonlight"].rich == () and PALETTES["moonlight"].colour(0).rich_xy is None

    # A custom scene with a vivid 85-95% colour gets a richer 98% colour for
    # Hue bulbs; a pastel or corner colour keeps none.
    assert check_point_in_lamps_reach(richer_xy((0.1800, 0.6500)), HUE_GAMUT)
    assert richer_xy((0.1800, 0.6500)) == (0.1722, 0.6688)
    assert richer_xy((0.6915, 0.3083)) is None
    assert richer_xy((0.35, 0.35)) is None
    custom = palette_from_stored({"colours": [[0.1800, 0.6500, 65], [0.6915, 0.3083, 50]], "white": [55, 3500], "drift_minutes": 3})
    assert custom.colour(0).rich_xy == (0.1722, 0.6688)
    assert custom.colour(1).rich_xy is None


def test_noticeable() -> None:
    relax = PRESETS["relax"]
    assert not noticeable(relax, relax)
    assert not noticeable(relax, Light(56.9, (0.5047, 0.4124), 2286))
    assert noticeable(relax, Light(57, relax.xy_color, relax.kelvin))
    assert noticeable(relax, Light(56, (0.5050, 0.4152), relax.kelvin))
    assert noticeable(relax, Light(56, relax.xy_color, 2287))


def test_moved_from() -> None:
    # The morning blend moves too little in a minute to count, a new phase always does.
    assert not natural_light(at("08:01"), SUN).moved_from(natural_light(at("08:00"), SUN))
    assert natural_light(at("08:10"), SUN).moved_from(natural_light(at("08:00"), SUN))
    assert natural_light(at("12:00"), SUN).moved_from(natural_light(at("11:59"), SUN))
    # The evening routine also moves when tonight's start or bedtime does.
    later = EveningSettings(**{**SETTINGS.__dict__, "bedtime_weeknight": 23 * 60 + 30})
    now = datetime.fromisoformat("2026-10-22T13:00")
    assert evening_routine(now, SUN.sunset, later).moved_from(evening_routine(now, SUN.sunset, SETTINGS))
    assert not evening_routine(now, SUN.sunset, SETTINGS).moved_from(evening_routine(now, SUN.sunset, SETTINGS))


def test_a_bedtime_in_the_hour_the_clocks_go_back() -> None:
    # Saturday night's bedtime is 01:30, and the clocks go back from 02:00 to
    # 01:00: past bedtime the first time round, it's still night the second.
    late = EveningSettings(**{**SETTINGS.__dict__, "bedtime_weekend": 90})
    first, second = (datetime(2026, 10, 25, 1, 10, tzinfo=ZoneInfo("Europe/London"), fold=fold) for fold in (0, 1))
    assert evening_routine(first, SUN.sunset, late).phase == "nightlight"
    assert evening_routine(second, SUN.sunset, late).phase == "night"


def test_a_bedtime_just_after_the_hour_the_clocks_go_back() -> None:
    # Saturday night's bedtime is 02:30, after the repeated hour: at 01:40
    # the second time round, it's still an hour off (wind-down, not night).
    later = EveningSettings(**{**SETTINGS.__dict__, "bedtime_weekend": 150})
    second = datetime(2026, 10, 25, 1, 40, tzinfo=ZoneInfo("Europe/London"), fold=1)
    assert evening_routine(second, SUN.sunset, later).phase == "wind_down"
    # It's night at 02:30, once.
    at_bedtime = datetime(2026, 10, 25, 2, 30, tzinfo=ZoneInfo("Europe/London"))
    assert evening_routine(at_bedtime, SUN.sunset, later).phase == "night"


def test_next_scene() -> None:
    assert next_scene("") == "natural"
    assert next_scene("natural") == "energize"
    assert next_scene("cool_bright") == "read"
    assert next_scene("read") == "relax"
    assert next_scene("rest") == "nightlight"
    assert next_scene("nightlight") == "natural"
    # The colour scenes aren't in the cycle: on to Natural light.
    assert next_scene("nebula") == "natural"
