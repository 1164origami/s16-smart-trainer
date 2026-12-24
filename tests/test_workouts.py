from pathlib import Path

import pytest

from s16trainer.workouts import RideClock, Stage, Workout, load_workout, parse_workout

ROOT = Path(__file__).resolve().parents[1]


def load_elements(xml):
    return parse_workout(f"<workout_file><name>Check</name><workout>{xml}</workout></workout_file>".encode())


def test_all_zwo_stages_and_file_order():
    workout = load_workout(ROOT / "examples" / "quick-check.zwo")
    assert workout.seconds == 60
    assert [stage.name for stage in workout.stages] == [
        "热身", "稳态", "间歇 1/2", "恢复 1/2", "间歇 2/2", "恢复 2/2", "渐变", "自由骑", "冷身"]
    assert workout.stages[1].watts(0, 220, 100) == 194
    assert workout.stages[1].watts(0, 220, 110) == 213
    assert workout.stages[1].cadence == (85, 85)
    assert workout.stages[-3].watts(2.5, 220, 100) == 138
    assert workout.stages[-2].watts(0, 220, 100) is None
    assert [workout.stages[-1].watts(t, 220, 100) for t in (0, 6)] == [143, 88]


def test_interval_cadence_and_cues():
    w = load_elements('<IntervalsT Repeat="2" OnDuration="45" OffDuration="10" OnPower="0.9" '
                      'OffPower="0.5" Cadence="100" CadenceResting="65"/>'
                      '<SteadyState Duration="4" Power="0.75" CadenceLow="80" CadenceHigh="90">'
                      '<textevent timeoffset="0.5" message="Spin"/>'
                      '</SteadyState>')
    assert [s.cadence for s in w.stages] == [(100, 100), (65, 65), (100, 100), (65, 65), (80, 90)]
    assert w.stages[-1].cues == ((0.5, "Spin"),)


@pytest.mark.parametrize("xml,match", [
    ('<MaxEffort Duration="20"/>', "MaxEffort"),
    ('<Ramp Duration="nan" PowerLow=".3" PowerHigh=".8"/>', "Duration"),
    ('<SteadyState Duration="60" Power="inf"/>', "Power"),
    ('<SteadyState Duration="60" Power="100" units="W"/>', "单位"),
    ('<IntervalsT Repeat="10000" OnDuration="30" OffDuration="30"/>', "Repeat"),
    ('', "时长"),
])
def test_malformed_or_unsupported_workouts_are_rejected(xml, match):
    with pytest.raises(ValueError, match=match):
        load_elements(xml)


def test_timing_jitter_pause_skip_and_natural_finish():
    w = Workout("demo", (Stage("A", 10), Stage("B", 12), Stage("C", 8)))
    clock = RideClock(w, 90)
    clock.pause(94.25)
    assert clock.timer(111) == 4.25
    clock.resume(120)
    clock.advance(126.75)
    assert clock.index == 1 and clock.stage_time(126.75) == 1
    assert clock.laps[0].timer == 10 and clock.laps[0].end == 35.75
    clock.skip(127)
    assert clock.index == 2 and clock.remaining(127) == 8
    clock.advance(139.5)
    assert clock.end == 135
    assert clock.timer(150) == 19.25 and clock.elapsed(150) == 45
    assert [lap.reason for lap in clock.laps] == ["completed", "skipped", "completed"]
    assert [entry.kind for entry in clock.events] == ["start", "pause", "resume", "stop"]
