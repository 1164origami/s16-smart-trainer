import subprocess
import sys

from s16trainer.analytics import summarize
from s16trainer.recording import Sample, export_activity, read_journal


def test_recovery_after_unclean_process_exit(tmp_path):
    script = """
import os
from pathlib import Path
import sys

from s16trainer.recording import Journal, Sample
from s16trainer.workouts import RideClock

root = Path(sys.argv[1])
clock = RideClock(None, 0)
journal = Journal(root, start=1794834230.1, metadata={'output': str(root / 'original')})
journal.checkpoint(clock, 0, Sample(0, 0, 0, 'Free'), sync=True)
journal.checkpoint(clock, 1, Sample(1, 1, 0, 'Free', power=122, power_source='ftms'), sync=True)
os._exit(17)
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], timeout=15)
    assert result.returncode == 17
    pending, = tmp_path.glob("*.pending.jsonl")
    raw = read_journal(pending)
    assert raw.reason == "recovered" and len(raw.samples) == 2
    output = tmp_path / "relocated"
    fit = export_activity(pending, output)
    assert fit.parent == output and fit.is_file() and not pending.exists()


def test_analytics_records_source_and_excludes_unmeasured_values():
    samples = [
        Sample(s, s, 0, "Steady", ftp=200, heart_rate=120 if s >= 30 else None, cadence=80,
               target_w=150, power=160, power_source="ftms")
        for s in range(600)
    ]
    workout = {"stages": [{"seconds": 800}]}
    stats = summarize(samples, 600, workout, 200)
    assert (stats["np_w"], stats["target_mae_w"], stats["course_completion_pct"]) == (160, 10, 75)
    assert stats["if"] is None and stats["tss"] is None and not stats["trusted_power"]
    assert stats["power"]["coverage_s"] == 600
    assert stats["heart_rate"]["coverage_s"] == sum(stats["max_hr_zone_s"]) == 570


def test_estimated_power_keeps_samples_without_producing_ftp_metrics():
    samples = [
        Sample(0, 0, 0, "Work", ftp=220, target_w=190, power=130, power_source="hr_estimated"),
        Sample(1, 1, 0, "Work", ftp=220, target_w=190),
    ]
    stats = summarize(samples, 2, None, 0)
    assert stats["power"] == {"average": 130, "max": 130, "coverage_s": 1}
    assert stats["power_sources"] == ["hr_estimated"]
    assert stats["ftp_zone_s"] is None
    assert stats["target_mae_w"] is None and stats["target_comparison_s"] == 0
    assert stats["hr_trimp"] is None and stats["aerobic_decoupling_pct"] is None


def test_hr_trimp_and_aerobic_decoupling_gear_cadence_proxy():
    # 24-min ride with no power meter: 1st half HR 125, 2nd half HR 135 at constant gear 22 & 80 rpm
    samples = [
        Sample(s, s, 0, "Z2", cadence=80.0, resistance=22,
               heart_rate=125 if s < 720 else 135)
        for s in range(1440)
    ]
    stats = summarize(samples, 1440, None, 191)
    assert stats["trusted_power"] is False and stats["tss"] is None
    assert stats["hr_trimp"] is not None and 15 < stats["hr_trimp"] < 60
    assert stats["decoupling_basis"] == "gear_cadence"
    assert stats["aerobic_decoupling_pct"] is not None and 5.0 < stats["aerobic_decoupling_pct"] < 10.0
    assert stats["est_kcal_hr"] is not None and stats["est_kcal_hr"] > 120


def test_chart_smart_axis_bounds_zooms_baseline_for_clear_contrast():
    from s16trainer.charts import _smart_axis_bounds

    # Real S16 hr_estimate watts (~100-150 W) should start around 80 W (never 0 W)
    lo_w, hi_w = _smart_axis_bounds([102, 118, 128, 136, 148], is_gear=False)
    assert 70 <= lo_w <= 90 and 155 <= hi_w <= 170
    # Gear-only mode (14-25) should start near 10 (never 0)
    lo_g, hi_g = _smart_axis_bounds([14, 18, 22, 24, 25], is_gear=True)
    assert lo_g == 10 and hi_g == 27
