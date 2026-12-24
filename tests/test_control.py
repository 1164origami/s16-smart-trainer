import pytest

from s16trainer.control import PowerMap, limit_automatic


def test_map_interpolation_range_and_deadband():
    mapping = PowerMap.from_points([(5, 70, 80), (5, 90, 120), (15, 70, 180), (15, 90, 220)])
    levels = tuple(range(1, 33))
    assert mapping.power(10, 80) == 150
    assert mapping.power(10, 105) is None and mapping.power(4, 80) is None
    assert mapping.lookup(155, 80, levels, 10)[0] == 10
    assert mapping.lookup(340, 80, levels, 10) == (15, "超出当前踏频下的可控范围")
    assert mapping.lookup(150, 100, levels, 10)[0] is None


@pytest.mark.parametrize("cadence", [None, 0, 44.9])
def test_increase_blocked_for_missing_or_low_cadence(cadence):
    assert limit_automatic(20, 5, cadence, tuple(range(1, 33)), 4)[0] is None


def test_maximum_step_interval_rate_and_spacing():
    levels = tuple(range(1, 33))
    assert limit_automatic(32, 4, 85, levels, 1.99)[0] is None
    assert limit_automatic(32, 4, 85, levels, 2)[0] == 6
    assert limit_automatic(1, 4, 85, levels, 15)[0] == 2
    assert limit_automatic(8, None, 80, levels, 5)[0] is None
    assert limit_automatic(8, 2, 100, (2, 5, 8), 8)[0] is None
