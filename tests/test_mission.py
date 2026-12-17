"""INAV .mission parsing, and the offline area fix for maps showing copies of the world."""
from pathlib import Path

import pytest

from app import mission
from app.backend import normalize_bbox
from app.tiles import validate_area

SAMPLE = (Path(__file__).parent / "data" / "sample.mission").read_text(encoding="utf-8")


def test_parses_an_inav_mission():
    wps = mission.parse(SAMPLE)
    assert [w["action"] for w in wps] == ["WAYPOINT", "WAYPOINT", "POSHOLD_TIME", "RTH"]
    assert wps[1] == {"no": 2, "action": "WAYPOINT", "lat": 47.4, "lon": 8.55, "alt": 80.0,
                      "p1": 0.0, "p2": 0.0, "p3": 0.0, "flag": 0}
    assert wps[3]["flag"] == 165
    s = mission.summary(wps)
    assert s["count"] == 4 and s["max_alt"] == 80 and s["rth"] and 400 < s["dist"] < 800
    assert mission.command(wps) == {"cmd": "mis_up", "wps": wps}


@pytest.mark.parametrize("text, err", [
    ("not xml", "not an INAV mission"),
    ("<mission/>", "no waypoints"),
    ('<mission><missionitem action="FLIP" lat="1" lon="1"/></mission>', "unknown action"),
    ('<mission><missionitem action="WAYPOINT" lat="95" lon="1"/></mission>', "bad position"),
    ('<mission><missionitem action="WAYPOINT" lat="0" lon="0"/></mission>', "bad position"),
    ('<mission><missionitem lat="x" lon="1"/></mission>', "not a number"),
    ('<!DOCTYPE m [<!ENTITY a "b">]><mission/>', "not an INAV mission"),
    ("<mission>" + '<missionitem lat="1" lon="1"/>' * 121 + "</mission>", "at most 120"),
])
def test_rejects_bad_files(text, err):
    with pytest.raises(ValueError, match=err):
        mission.parse(text)


def test_area_from_a_copy_of_the_world():
    # Los Angeles reached on the copy of the world east of the main one: lon + 360
    bbox = normalize_bbox([33.95, -118.05 + 360, 34.05, -117.95 + 360])
    assert bbox == pytest.approx([33.95, -118.05, 34.05, -117.95])
    assert validate_area("esri", bbox, 13, 14) is None
    assert normalize_bbox([33.9, -118.0 - 720, 34.0, -117.9 - 720]) == pytest.approx([33.9, -118.0, 34.0, -117.9])
    assert normalize_bbox([-89, -500, 89, 500]) == [-85.0, -180.0, 85.0, 180.0]
    assert normalize_bbox([10, 179.5, 11, 180.5]) == pytest.approx([10, 179.5, 11, 180])   # crossing: clipped
