from dataclasses import replace

import pytest

import findmy_app_source
from findmy_app_source import (FindMyAppError, FindMyAppSource, find_row, parse_age, parse_row,
                               zone_for)
from incident import State, step
from tests.test_incident import RULES, T0

HOME = ("Main Rd, Springfield",)
VAGUE = ("Springfield, OH",)
ROW = "Dad Tracker\u00a0·\u00a02.2 mi\u00a0·\u00a0{}\u00a0·\u00a0{}\u00a0·\u00a0Shared with X and 1 more"


def src(tmp_path):
    return FindMyAppSource("Dad Tracker", 2.2, 0.1, HOME, VAGUE, tmp_path / "s.json")


def row(place="Main Rd, Springfield", age="6 min. ago", dist="2.2 mi"):
    return parse_row(ROW.format(place, age).replace("2.2 mi", dist))


def zone(r):
    return zone_for(r, 2.2, 0.1, HOME, VAGUE)


def test_parses_real_rows():
    r = row()
    assert (r.distance_mi, r.place, r.age_min_s, r.age_max_s) == (2.2, "Main Rd, Springfield", 360, 420)
    near = parse_row("Dad Tracker · Nearby · Home · Now")
    assert (near.distance_mi, near.place, near.age_min_s) == (None, "Home", 0)
    assert parse_row("Dad Tracker · No location found") is None
    with pytest.raises(FindMyAppError):
        parse_row("Dad Tracker · something new")


def test_age_formats():
    assert parse_age("6 minutes ago")[0] == parse_age("6 min. ago")[0] == 360
    assert parse_age("2 hr. ago") == (7200, 10800)
    assert parse_age("Main Rd, Springfield") is None


def test_exact_item_name_only():
    nodes = [{"id": "ListEntityRow", "desc": f"{n}\u00a0· Nearby · Home · Now"}
             for n in ("Dad Tracker 2", "Dad Tracker")] + [{"desc": "Dad Tracker,Map pin"}]
    assert find_row(nodes, "Dad Tracker").startswith("Dad Tracker\u00a0")
    with pytest.raises(FindMyAppError, match="Items tab"):
        find_row(nodes, "Missing")


def test_zones():
    assert zone(row()) == zone(row(dist="2.3 mi")) == zone(row(dist="2.1 mi")) == "home"
    assert zone(row(dist="2.4 mi")) == zone(row(dist="2.0 mi")) == "away"
    assert zone(row("Springfield, OH")) == "uncertain"
    assert zone(row("Springfield, OH", dist="3.0 mi")) == "away"
    assert zone(row("Oak St, Shelbyville")) == "away"
    assert zone(parse_row("Dad Tracker · Nearby · Home · Now")) == "away"


def test_one_report_cannot_confirm_away_twice(tmp_path):
    s, state, rules = src(tmp_path), State(), replace(RULES, away_confirm_fixes=2)
    far = lambda age: row("Oak St, Shelbyville", age, "5.0 mi")
    assert not step(state, rules, T0, s.fix_from_row(far("6 min. ago"), T0))
    assert not step(state, rules, T0 + 300, s.fix_from_row(far("11 min. ago"), T0 + 300))
    assert state.away_streak == 1
    acts = step(state, rules, T0 + 600, s.fix_from_row(far("1 min. ago"), T0 + 600))
    text = next(a for a in acts if a.kind == "away_sms")
    assert "near Oak St, Shelbyville" in text.text and text.url is None


def test_hour_old_report_does_not_look_fresh(tmp_path):
    s = src(tmp_path)
    first = s.fix_from_row(row(age="2 hr. ago"), T0)
    assert s.fix_from_row(row(age="2 hr. ago"), T0 + 1500).ts == first.ts


def test_vague_label_for_same_report_keeps_home(tmp_path):
    s = src(tmp_path)
    s.fix_from_row(row(age="6 min. ago"), T0)
    assert s.fix_from_row(row("Springfield, OH", "7 min. ago"), T0 + 60).zone == "home"


def test_frozen_window_is_an_error_not_a_fresh_fix(tmp_path):
    s = src(tmp_path)
    for i in range(3):
        s.fix_from_row(row(), T0 + 300 * i)
    with pytest.raises(FindMyAppError, match="stopped updating"):
        s.fix_from_row(row(), T0 + 900)


def _paused_source(tmp_path, monkeypatch, ages):
    calls, s = [], src(tmp_path)
    reads = iter([{"id": "ListEntityRow", "desc": ROW.format("Springfield, OH", a)}] for a in ages)
    monkeypatch.setattr(s, "_read_screen", lambda: next(reads))
    monkeypatch.setattr(findmy_app_source, "_front_app", lambda: "com.example.editor")
    monkeypatch.setattr(findmy_app_source.time, "sleep", lambda _: None)
    monkeypatch.setattr(findmy_app_source.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    return s, calls


def test_paused_app_is_woken_and_focus_returned(tmp_path, monkeypatch):
    s, calls = _paused_source(tmp_path, monkeypatch, ["Paused", "5 min. ago"])
    assert s._read_row().age_min_s == 300
    assert calls == [["/usr/bin/open", "-a", "FindMy"], ["/usr/bin/open", "-b", "com.example.editor"]]


def test_still_paused_is_an_error(tmp_path, monkeypatch):
    s, calls = _paused_source(tmp_path, monkeypatch, ["Paused"] * 4)
    with pytest.raises(FindMyAppError, match="paused"):
        s._read_row()
    assert calls[-1] == ["/usr/bin/open", "-b", "com.example.editor"]
