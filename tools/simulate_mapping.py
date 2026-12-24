"""Exercise calibrated lookup and optional FTMS feedback on synthetic hardware."""

import argparse
import asyncio
import json
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory

from s16trainer.bluetooth import Connections
from s16trainer.calibration import Calibration
from s16trainer.mock import MOCK_BIKE, MockTransport
from s16trainer.recording import read_journal
from s16trainer.trainer import Trainer
from s16trainer.workouts import Stage, Workout

TARGETS = ((70, 120), (85, 145), (100, 215), (70, 600))


async def simulate(directory: Path) -> dict:
    second = 0
    now = lambda: second
    transport = MockTransport(now, auto_emit=False)
    links = Connections(transport, now=now, retry_delay=0.005)
    try:
        await links.select("bike", MOCK_BIKE)
        async with asyncio.timeout(1):
            while not links.can_control:
                await asyncio.sleep(0.005)
        tr = Trainer(links, directory)
        cal = Calibration((5, 10, 15, 20, 25), (60, 70, 80, 90, 100), 10, 3)
        for level, rpm in cal.plan:
            transport.cadence = rpm
            for _ in range(17):
                if transport.level == level:
                    break
                second += 2
                transport.emit()
                await tr.apply_calibration(level, lambda: True)
            assert transport.level == level
            while cal.target == (level, rpm):
                second += 1
                transport.emit()
                tele = links.telemetry
                cal.observe(second, tele.bike_value("resistance", second), tele.bike_value("cadence", second),
                            tele.bike_value("power", second))
                assert second <= 600
        tr.power_map = cal.save(directory / "mock-calibration.json", "mock")
        assert tr.power_map.feedback_ok
        tr.feedback_enabled = True
        tr.set_mode("mapping")
        transport.power_factor = .89  # Inject drift exclusively in the simulator.
        tr.workout = Workout("模拟功率跟随", tuple(
            Stage(f"{w} W", 50, w / 220, w / 220) for _, w in TARGETS))
        transport.cadence = TARGETS[0][0]
        transport.emit()
        origin = second
        tr.start(directory, 1794834230.125)
        moves = [[] for _ in TARGETS]
        outside = False
        for offset in range(1, 201):
            second = origin + offset
            index = min(3, offset // 50)
            transport.cadence = TARGETS[index][0]
            transport.emit()
            tr.tick()
            if ack := await tr.apply_automatic():
                moves[index].append((offset % 50, ack))
            if "超出当前踏频下的可控范围" in tr.control_message:
                outside = True
        assert tr.finished and outside
        data = read_journal(tr.finished)
        metrics = []
        for i, (rpm, target) in enumerate(TARGETS):
            samples = [s for s in data.samples if s.stage_index == i]
            errors = [abs(s.power - target) for s in samples]
            settling = next((t for t in range(len(errors) - 4) if max(errors[t:t + 5]) <= 8), None)
            metrics.append({
                "cadence_rpm": rpm, "target_w": target, "reachable": i != 3,
                "instant_abs_error_mean_w": round(fmean(errors), 2),
                "final_10s_abs_error_mean_w": round(fmean(errors[-10:]), 2),
                "seconds_until_5_consecutive_samples_within_8w": settling,
                "commands_per_minute": round(len(moves[i]) * 60 / len(samples), 1),
                "ftms_resistance_changes": moves[i],
            })
        assert all(item["final_10s_abs_error_mean_w"] < 15 for item in metrics[:3])
        assert metrics[3]["seconds_until_5_consecutive_samples_within_8w"] is None
        return {"device": "Mock BLE (synthetic)", "real_s16_precision": None,
                "calibration_points": len(cal.points), "feedback_eligible": tr.power_map.feedback_ok,
                "simulated_power_factor_after_calibration": transport.power_factor, "targets": metrics}
    finally:
        await links.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="s16-mapping-") as temp:
        report = asyncio.run(simulate(Path(temp)))
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
