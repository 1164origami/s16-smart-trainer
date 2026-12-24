import json

from s16trainer.calibration import configure
from s16trainer.control import PowerMap


def test_stability_outlier_filter_version_and_external_reference(tmp_path):
    run = configure("5, 10, 15", "60,80,100", 10, 3)
    t = 0
    for level, rpm in run.plan:
        t += 1
        run.observe(t, level, rpm - 6, 90)
        assert "稳定踏频" in run.message
        for i in range(14):
            t += 1
            w = 9 * level + rpm
            run.observe(t, level, rpm + .5, w + 120 if i == 8 else w)
        point = run.points[-1]
        assert (point.power_w, point.rejected, point.samples, point.rmse_w) == (w, 1, 10, 0)
        assert point.mean_rpm == rpm + .5
    assert run.target is None and len(run.points) == 9
    ref = PowerMap.from_points(((level, rpm, 9 * level + rpm - 4) for level, rpm in run.plan),
                               "external_meter")
    path = tmp_path / "calibration.json"
    profile = run.save(path, "ftms", ref)
    assert profile.feedback_ok and PowerMap.load(path) == profile
    assert not PowerMap.load(path.with_suffix(".csv")).feedback_ok
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["source"] == "ftms" and document["reference_version"] == ref.version
    assert all(point["external_error_w"] == 4 for point in document["points"])


def test_feedback_is_bounded_and_quantization_aware():
    points = [(level, rpm, 12 * level + (rpm - 80) * 2) for level in (5, 10, 15, 20)
              for rpm in (60, 80, 100)]
    profile = PowerMap.from_points(points, "ftms")
    assert not profile.feedback_ok
    levels = tuple(range(1, 33))
    assert profile.correct(144, 128, 80, 12, 12, levels)[0] == 13
    assert profile.correct(144, 141, 80, 12, 12, levels)[0] == 12
    assert profile.correct(144, 118, 80, 14, 12, levels)[0] == 14
    assert profile.correct(144, 167, 80, 12, 12, levels)[0] == 11
